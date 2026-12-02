"""Run the pinned Meta-Harness loop in the worker engine loop (SKY-722).

The loop of :class:`native_engines.MetaHarnessEngine` runs here unchanged. Only
its proposer session changes: the ``claude`` CLI in a long-lived box becomes one
harness step, ``ctx.propose`` (SKY-1090, SKY-1092). The step runs the run's
coding agent (Pi by default, or the contract file's ``[proposer] entry``) once
in a box, as one committed ``command`` step, so a killed run replays it.

A version is a repository tree (SKY-825). Each session works on the frontier
leader's tree, with the engine's workspace files under ``.meta-harness/``. The
tree that the step leaves, without that folder, is the iteration's one
candidate. The engine names it and benchmarks it as the native loop does. After
a session, the engine reads back only the notes in ``pending_eval.json`` and the
reports.

The engine runs only on a repository run in the worker engine loop (SKY-728).
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import posixpath
from collections.abc import Iterator
from typing import Any

from gepa.oa.budget import BudgetExhausted
from gepa.oa.config import OptimizeAnythingConfig
from gepa.oa.task import Task as UpstreamTask

from .... import run_log
from ....exceptions import ServiceError
from . import loop_tools, native_engines, sandbox_log
from .feedback import emit_candidate, emit_case_scored, emit_scorer_feedback
from .native_runtime import (
    assert_metric_absent,
    native_task_payload,
    sanitize_side_info,
)
from .protocol import (
    BudgetExhaustedError,
    Candidate,
    EngineContext,
    EvalServer,
    FileTooLargeError,
    Result,
    Task,
    candidate_key,
    fill_unscored,
)
from .runner import side_info_json_default

# The workspace folder of a repository run, relative to the repository root.
_REPO_LAB = ".meta-harness"
# The worker holds the carried reports in memory at each session's tree write, so a repository run carries at most
# this many report bytes, as AutoResearch caps its carried lab.
_MAX_REPORT_BYTES = 4 * native_engines.MAX_CANDIDATE_BYTES

_TMP_SCRATCH = "Draft the change in a scratch file under `/tmp/`"
_REPO_SCRATCH = f"Draft the change in a scratch file under `{_REPO_LAB}/scratch/`"

logger = logging.getLogger(__name__)


class _UpstreamServer:
    """Answer the gepa.oa server calls that Meta-Harness makes with the host eval server.

    It names cases by position and versions by registration order, and it sends
    the same ``case_scored`` and ``candidate`` progress events as the native
    runtime, so the climb view does not change. It scores one case at a time in
    the caller's thread, so each step has a fixed place in the agent's log.
    """

    def __init__(self, server: EvalServer, cases: list[Any], ctx: EngineContext) -> None:
        """Bind the adapter to the host eval server.

        Args:
            server: The host eval server.
            cases: The task's cases; the scorer gets these, never the proposer.
            ctx: The engine context, for its progress sink.
        """
        self._server = server
        self._cases = {str(index): case for index, case in enumerate(cases)}
        self._progress = ctx.progress_callback
        self._ids: dict[str, int] = {}
        self._sweeps: dict[str, list[tuple[str, float]]] = {}
        # The server records a metric error only for a scorer crash, so the adapter keeps the versions that
        # scored NaN or infinite on a case: those crashed too, and must get no score (SKY-751).
        self._non_finite: set[str] = set()
        self.budget = loop_tools.Budget(server)
        self.eval_log: list[dict[str, Any]] = []

    def iter_split(self, split: str) -> Iterator[tuple[str, Any]]:
        """Yield the cases of a split: all cases are the train split.

        Args:
            split: ``train`` or ``val``.

        Returns:
            ``(case id, case)`` pairs.
        """
        return iter(self._cases.items() if split == "train" else ())

    def evaluate_examples(
        self, candidate: str, example_ids: list[str] | None = None, split: str | None = None
    ) -> tuple[float, dict[str, Any]]:
        """Score a candidate on cases, and fill each null case with the sweep's scored mean (SKY-367).

        Args:
            candidate: The candidate text.
            example_ids: The case ids, or ``None`` for every case.
            split: Not used; Meta-Harness names its cases.

        Returns:
            The mean and the per-case ``scores`` and ``infos``, with the null cases under
            ``UNSCORED_CASES_KEY``.

        Raises:
            BudgetExhausted: When the budget cannot score every case.
        """
        del split
        ids = list(self._cases) if example_ids is None else [eid for eid in example_ids if eid in self._cases]
        pairs: list[tuple[str, Any]] = [(eid, self._cases[eid]) for eid in ids] or [("_single", None)]
        if self.budget.remaining < len(pairs):
            raise BudgetExhausted(f"Not enough budget to evaluate all examples: {self.budget.remaining} remaining")
        trial = self._register(candidate)
        if set(ids) == set(self._cases):
            # The native runner logs this before each full sweep, so the run log reads the same on both paths.
            native_engines.log_event(
                "candidate.eval.start",
                f"Evaluating candidate {trial} on {len(ids)} cases",
                candidate=trial,
                cases=len(ids),
            )
        scores: list[float | None] = []
        infos: dict[str, Any] = {}
        for eid, case in pairs:
            try:
                # As in the native mailbox, the scope tags the scorer's events and its model calls.
                with sandbox_log.event_scope(candidate=str(trial), case=eid):
                    score, info = self._server.evaluate(candidate, case)
            except BudgetExhaustedError as error:
                raise BudgetExhausted(str(error)) from error
            scores.append(score)
            # The engine writes these into the proposer's workspace, and a scorer error can hold a traceback
            # with metric source, so the proposer gets one line (as from the native mailbox).
            infos[eid] = sanitize_side_info(info)
            if score is not None and math.isfinite(score) and isinstance(info, dict):
                emit_scorer_feedback(
                    self._progress,
                    example_id="?" if case is None else eid,
                    score=float(score),
                    side_info=info,
                    candidate_id=str(trial),
                )
            # As in the native runner, a NaN or infinite score is no score for the climb view.
            if score is not None and math.isfinite(score) and case is not None:
                logger.info(
                    "Candidate %s scored %.4f on case %s",
                    trial,
                    float(score),
                    eid,
                    extra=run_log.event_extra(
                        source="engine",
                        event="case.scored",
                        fields={"score": float(score), "total": len(pairs)},
                        candidate=trial,
                        case=eid,
                    ),
                )
                emit_case_scored(self._progress, trial=trial, example_id=eid, score=score, total=len(pairs))
        # As in the native runner, a NaN or infinite case is a metric error: it must not make the mean
        # non-finite, and it marks the version as crashed.
        scored = [score if score is not None and math.isfinite(score) else None for score in scores]
        filled = fill_unscored([candidate] * len(scored), scored)
        names = [eid for eid, _ in pairs]
        if any(score is not None and not math.isfinite(score) for score in scores):
            self._non_finite.add(candidate_key(candidate))
        self._sweeps[candidate_key(candidate)] = [
            (eid, score) for eid, score in zip(names, scored, strict=True) if score is not None
        ]
        # A sweep that scored no case lists every case, as in the native runner, so no engine ranks it as scored.
        return sum(filled) / len(filled), {
            "scores": dict(zip(names, filled, strict=True)),
            "infos": infos,
            "num_evaluated": len(pairs),
            native_engines.UNSCORED_CASES_KEY: [eid for eid, score in zip(names, scored, strict=True) if score is None],
        }

    def log_progress(
        self, val_score: float, candidate: str | None = None, reflection_cost: float = 0.0
    ) -> dict[str, Any]:
        """Send a benchmarked candidate to the climb view, as the native runtime does.

        Args:
            val_score: The candidate's mean.
            candidate: The candidate text.
            reflection_cost: Not used.

        Returns:
            The score, as the gepa.oa server returns it.
        """
        del reflection_cost
        # A version with a metric error on every case has no finite mean, but it still shows, with no score.
        if isinstance(candidate, str) and (math.isfinite(val_score) or self.crashed(candidate)):
            # A version with a crashed case shows no score (SKY-350, SKY-367).
            shown = None if self.crashed(candidate) else val_score
            trial = self._register(candidate)
            logger.info(
                "Candidate %s scored %s after %s evaluations",
                trial,
                "no score (a case crashed)" if shown is None else f"{shown:.4f}",
                self._server.used,
                extra=run_log.event_extra(
                    source="engine",
                    event="candidate.scored",
                    fields={"score": shown, "total_evals": self._server.used},
                    candidate=trial,
                ),
            )
            emit_candidate(
                self._progress,
                candidate_id=str(trial),
                parent_id=None,
                generation=0,
                score=shown,
                per_example=[] if shown is None else self._sweeps.get(candidate_key(candidate), []),
                candidate=candidate,
                discovered_at_evals=self._server.used,
                iteration=None,
            )
        return {"val_score": val_score}

    def crashed(self, candidate: Candidate) -> bool:
        """Tell whether a version crashed on a case: a metric error, or a NaN or infinite score.

        Args:
            candidate: The version.

        Returns:
            ``True`` when the version must get no score.
        """
        return self._server.metric_error(candidate) is not None or candidate_key(candidate) in self._non_finite

    def _register(self, candidate: Candidate) -> int:
        """Give a candidate its id: its place in the order of first sweeps.

        Args:
            candidate: The candidate.

        Returns:
            The id.
        """
        return self._ids.setdefault(candidate_key(candidate), len(self._ids))


class _WorkerMetaHarness(native_engines.MetaHarnessEngine):
    """The native Meta-Harness loop, with each proposer session as one ``ctx.propose`` step on a repository."""

    record_timing = False

    def __init__(self, config: OptimizeAnythingConfig, ctx: EngineContext) -> None:
        """Build the native engine and bind the context.

        Args:
            config: The native engine's config.
            ctx: The engine loop's context, with its ``propose`` step, its tree calls and its repository seed.
        """
        super().__init__(config)
        self._ctx = ctx
        assert ctx.repo_seed is not None
        self._repo = ctx.repo_seed
        # A session leaves one tree, so an iteration has one candidate.
        self.candidates_per_iter = 1

    def _layout(self, task: UpstreamTask) -> None:
        """Create the native workspace, and add the repository's path rules to ``task.md``.

        Args:
            task: The upstream task.
        """
        super()._layout(task)
        rules = native_engines.repo_rules(
            {"editable_paths": self._repo.editable_paths or (".",), "readonly_paths": self._repo.readonly_paths}
        )
        with (self.work_dir / "task.md").open("a", encoding="utf-8") as brief:
            brief.write(rules)

    def skill(self) -> str:
        """Return the native skill for a repository: the candidate is the repository that the session leaves.

        Scratch files go in the workspace, and the candidate is not a file under ``agents/``.

        Returns:
            The skill text for the agent.
        """
        return native_engines.adapt(
            super().skill(),
            [
                (_TMP_SCRATCH, _REPO_SCRATCH),
                (
                    "   - `task.md` for the objective, background and the evaluation examples",
                    f"   - `{_REPO_LAB}/task.md` for the objective, background, the evaluation examples and the "
                    "paths you may change",
                ),
                (
                    "1. Copy a top-performing base candidate to `agents/<name>.txt`, then make targeted "
                    "modifications. This copy-then-edit approach keeps proven patterns.",
                    "1. The repository root holds the files of the frontier leader. Make targeted changes to them "
                    "in place. This edit-in-place approach keeps proven patterns.",
                ),
                (
                    "4. Validate: `test -s agents/<name>.txt && echo OK` — the file must exist and be non-empty; "
                    "its whole content is what gets evaluated.\n\n"
                    "Do not edit `task.md`. The benchmark reads exactly the files listed in `pending_eval.json`.",
                    f"4. Validate: re-read each file you changed. The repository you leave, without `{_REPO_LAB}/`, "
                    "is what gets evaluated.\n\n"
                    f"Do not edit `{_REPO_LAB}/task.md`, and change only the paths that it allows.",
                ),
                (
                    "**Combining candidates is valid.** Take the structure from candidate A and the strategy from "
                    "candidate B,",
                    "**You see only the leader's code.** The session gets the leader's files and no other "
                    "candidate's code. Reuse an idea from another candidate only through its hypothesis in "
                    "`evolution_summary.jsonl` and its feedback in `results/<candidate>/val.json`,",
                ),
                ('      "file": "agents/<name>.txt",\n', ""),
                (
                    "- Each candidate is a plain text file under `agents/`; its whole content is submitted to the "
                    "evaluator.\n"
                    "- `task.md` says what the candidate is for and how it is judged.\n"
                    "- `agents/seed.txt` is the starting candidate the run began from.",
                    f"- Each candidate is a version of the repository: the files you leave, without `{_REPO_LAB}/`.\n"
                    f"- `{_REPO_LAB}/task.md` says what the repository is for, how it is judged and which paths you "
                    "may change.\n"
                    "- The engine names each candidate `iter<N>`; `seed` is the repository the run began from.",
                ),
            ],
        )

    def _task_prompt(self, iteration: int) -> str:
        """Render the native prompt, with the workspace paths under ``.meta-harness/``.

        Args:
            iteration: One-based iteration number.

        Returns:
            The prompt text.
        """
        text = super()._task_prompt(iteration)
        logs = self.logs_dir.relative_to(self.work_dir).as_posix()
        text = text.replace(f"`{logs}", f"`{_REPO_LAB}/{logs}").replace("`.claude/", f"`{_REPO_LAB}/.claude/")
        return native_engines.adapt(
            text,
            [
                (
                    "Follow the meta-harness skill",
                    "The repository root holds the files of the frontier leader: change them in place. The files "
                    f"you leave, without `{_REPO_LAB}/`, are this iteration's candidate.\n\n"
                    "Follow the meta-harness skill",
                )
            ],
        )

    def _propose(self, iteration: int, remaining_cost: float | None) -> native_engines.ProposerOutcome:
        """Run one proposer session as one ``ctx.propose`` step on the frontier leader's tree.

        The task text holds the skill, the prompt and the main workspace files; the workspace is also in the tree
        under ``.meta-harness/``. A failed step returns its start tree, so the iteration gets no candidate and the
        run goes on.

        Args:
            iteration: One-based iteration number.
            remaining_cost: Not used: the agent's model calls spend through the run's gateway budget.

        Returns:
            The session's outcome.
        """
        del remaining_cost
        pending = self.logs_dir / "pending_eval.json"
        # A tree write cannot delete a file, so an empty file stands for no candidates.
        pending.write_text("", encoding="utf-8")
        # The local ``agents/`` files hold tree ids, which mean nothing to the agent.
        files = {
            path.relative_to(self.work_dir).as_posix(): path.read_bytes()
            for path in sorted(self.work_dir.rglob("*"))
            if path.is_file() and path.relative_to(self.work_dir).parts[0] != "agents"
        }
        # A tree holds only files, so an empty folder of the layout (such as ``logs/run/reports``) gets a marker
        # file; without it, the folder is missing and the agent's first write into it fails.
        files.update(
            {
                f"{path.relative_to(self.work_dir).as_posix()}/.keep": b""
                for path in sorted(self.work_dir.rglob("*"))
                if path.is_dir() and not any(path.iterdir())
            }
        )
        leader = self._leader()
        parent = self._repo.tree_id if leader is None else leader[0]
        logs = self.logs_dir.relative_to(self.work_dir).as_posix()
        task = loop_tools.task_text(
            f"{self.skill()}\n\n{self._task_prompt(iteration)}",
            _REPO_LAB,
            files,
            ("task.md", f"{logs}/evolution_summary.jsonl", f"{logs}/frontier_val.json"),
        )
        start = loop_tools.put_lab(self._ctx, parent, _REPO_LAB, files)
        tree = self._ctx.propose(task.decode("utf-8", "replace"), start)
        self._repo_pull(iteration, start, tree, parent)
        return native_engines.ProposerOutcome(
            session_id=f"iter{iteration}",
            cost_usd=0.0,
            is_error=False,
            text="",
            budget_exhausted=False,
            killed=False,
        )

    def _repo_pull(self, iteration: int, start: str, tree: str, parent: str) -> None:
        """Turn the tree that a repository session left into the iteration's one candidate.

        The agent's ``pending_eval.json`` gives only the notes of the row (hypothesis, axis, components). The engine
        writes the version's tree id to ``agents/iter<N>.txt`` and a local ``pending_eval.json`` that lists it, so the
        native iteration benchmarks the tree. A version that is the parent or an earlier candidate gets no benchmark.
        The reports in the tree, in sorted order up to ``_MAX_REPORT_BYTES``, replace the local reports.

        Args:
            iteration: One-based iteration number.
            start: The session's first tree, the parent with the workspace.
            tree: The session's last tree.
            parent: The tree of the version that the session started from.
        """
        assert self._ctx.read_file is not None
        assert self._ctx.list_files is not None
        logs = self.logs_dir.relative_to(self.work_dir).as_posix()
        pending = self.logs_dir / "pending_eval.json"
        try:
            data = self._ctx.read_file(tree, f"{_REPO_LAB}/{logs}/pending_eval.json", native_engines.MAX_PENDING_BYTES)
        except FileTooLargeError:
            data = None
        pending.write_bytes(data or b"")
        notes = next(iter(self._read_pending(pending)), {})
        # The reports carry over to the next session, which starts from the leader's tree with a fresh workspace.
        reports = f"{_REPO_LAB}/{logs}/reports/"
        listed = sorted(self._ctx.list_files(tree, reports.rstrip("/")) or [])
        local_reports = self.logs_dir / "reports"
        names = {posixpath.normpath(path.removeprefix(reports)) for path in listed}
        # A report that the agent deleted must not come back from an earlier session.
        for file in sorted(local_reports.rglob("*")):
            if file.is_file() and file.relative_to(local_reports).as_posix() not in names:
                file.unlink()
        total = 0
        # The tree's sorted listing decides which reports fit under the total cap, so a resume keeps the same ones.
        for path in listed:
            local = posixpath.normpath(path.removeprefix(reports))
            if local.startswith(("..", "/")) or posixpath.basename(local) == ".keep":
                continue
            try:
                content = self._ctx.read_file(
                    tree, path, min(native_engines.MAX_CANDIDATE_BYTES, _MAX_REPORT_BYTES - total)
                )
            except FileTooLargeError:
                content = None
            # A report that the local file system refuses still counts, so the tree alone decides each skip.
            total += len(content or b"")
            with contextlib.suppress(OSError):
                target = local_reports / local
                if content is None:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
        version = loop_tools.drop_lab(self._ctx, start, tree, parent, _REPO_LAB)
        if version is None or any(entry["candidate"] == version for entry in self.results.values()):
            pending.write_text("", encoding="utf-8")
            return
        name = f"iter{iteration}"
        (self.work_dir / "agents" / f"{name}.txt").write_text(version, encoding="utf-8")
        spec = {key: notes[key] for key in ("hypothesis", "axis", "base_system", "components") if key in notes}
        spec.update({"name": name, "file": f"agents/{name}.txt"})
        pending.write_text(json.dumps({"iteration": iteration, "candidates": [spec]}), encoding="utf-8")


class MetaHarnessEngine:
    """Run the pinned Meta-Harness loop in the worker engine loop."""

    name = "meta_harness"

    def run(self, task: Task, server: EvalServer, ctx: EngineContext) -> Result:
        """Run the unchanged loop, with each proposer session as one ``ctx.propose`` step.

        Args:
            task: Optimization inputs.
            server: Skynet scorer and budget.
            ctx: The engine loop's context; ``native_options`` gives the optional proposer knobs.

        Returns:
            The frontier's best candidate and the loop's evidence.

        Raises:
            ServiceError: When the context is not a repository run's in the worker engine loop, when the run would
                expose the metric source, or when the repository has a file at the workspace path.
            BudgetExhaustedError: When no scorer call is left.
            RuntimeError: When the budget cannot score the seed on every case.
        """
        if ctx.repo_seed is None or None in (
            ctx.proposer,
            ctx.run_command,
            ctx.put_files,
            ctx.read_file,
            ctx.list_files,
        ):
            raise ServiceError("Meta-Harness runs only on a repository run in the worker engine loop.")
        options = ctx.native_options
        # The candidate is a tree id, so the seed is the visible seed tree.
        seed_tree = loop_tools.repo_seed_tree(ctx, _REPO_LAB, "Meta-Harness")
        payload = native_task_payload(self.name, task)
        # The native runtime checks the same document before it writes it into the box.
        assert_metric_absent(json.dumps(payload, default=side_info_json_default), task)
        payload["seed_candidate"] = seed_tree
        if server.remaining <= 0:
            raise BudgetExhaustedError("The native optimizer evaluation budget is exhausted.")
        # The loop sweeps the seed on every case before any session, and a seed with no score fails the run.
        # Not BudgetExhaustedError: an Auto lane has its own small allowance, and that error fails the whole Auto run.
        sweep = max(1, len(task.cases))
        if server.remaining < sweep:
            raise RuntimeError(
                f"Meta-Harness needs {sweep} evaluation units to score the seed, but only {server.remaining} are left."
            )
        engine_config: dict[str, Any] = {"model": options.model if options else ""}
        if ctx.max_iterations is not None:
            engine_config["max_iterations"] = ctx.max_iterations
        if options is not None and options.proposer.max_candidates_per_iter is not None:
            engine_config["max_candidates_per_iter"] = options.proposer.max_candidates_per_iter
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
        worker = _WorkerMetaHarness(config, ctx)
        adapter = _UpstreamServer(server, list(task.cases), ctx)
        upstream = worker.run(UpstreamTask(**payload), adapter)
        # A best version with no finite mean, or with a crashed case, has no score (SKY-350, SKY-367, SKY-751).
        scored = math.isfinite(upstream.best_score) and not adapter.crashed(upstream.best_candidate)
        return Result(
            best_candidate=upstream.best_candidate,
            best_score=upstream.best_score if scored else None,
            total_evals=server.used,
            metadata={**upstream.metadata, "upstream_revision": native_engines.META_HARNESS_REVISION},
        )
