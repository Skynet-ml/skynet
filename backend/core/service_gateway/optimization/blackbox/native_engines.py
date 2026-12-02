"""The AutoResearch loop behind the gepa.oa ``Engine`` contract.

The worker engine loop subclasses this loop (``autoresearch.py``, SKY-728).
AutoResearch is Skynet's own engine: round-based, directive-driven research
over a per-example Pareto frontier, with the evidence recorded by the engine
rather than by the agent.

Attribution, MIT-licensed: gepa.oa, Copyright (c) 2025 Lakshya A Agrawal
(gepa-ai/gepa). The license text ships in ``backend/THIRD_PARTY_NOTICES.md``.
"""

from __future__ import annotations

import json
import logging
import math
import shutil
import threading
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gepa.oa.config import OptimizeAnythingConfig
from gepa.oa.engine import Result
from gepa.oa.eval_server import EvalServer
from gepa.oa.task import Task, seed_as_text

from . import repo_tree

AUTORESEARCH_VERSION = "1"
# Mirrors core.run_log.RECORD_ATTR: this module runs in the sandbox without Skynet's code.
RUN_LOG_ATTR = "run_log"
run_log = logging.getLogger("app.engine")


def log_event(
    event: str,
    message: str,
    *,
    level: int = logging.INFO,
    source: str = "engine",
    candidate: Any = None,
    case: Any = None,
    **fields: Any,
) -> None:
    """Log one typed run event, which the runner streams to the job's run log.

    Args:
        event: Event name, such as ``proposer.done``.
        message: Human-readable line.
        level: Logging level.
        source: ``engine`` or ``proposer``.
        candidate: Candidate the event belongs to.
        case: Case the event belongs to.
        **fields: JSON-serializable event payload.
    """
    run_log.log(
        level,
        "%s",
        message,
        extra={
            RUN_LOG_ATTR: {
                "source": source,
                "event": event,
                "fields": fields or None,
                "candidate": None if candidate is None else str(candidate),
                "case": None if case is None else str(case),
            }
        },
    )


BUDGET_EXHAUSTED_MARKER = "BUDGET_EXHAUSTED"
# The CLI stderr tail carried into a failed run's error and its run log.
_FAILURE_TAIL_CHARS = 2000

# AutoResearch tuning: frontier and dossier sizes keep STATE.md readable; the
# stale-round thresholds decide when to change tack and when to stop paying for
# rounds that no longer move the leader.
_FRONTIER_SIZE = 4
_LEADERBOARD_SIZE = 10
_DOSSIER_EXAMPLES = 5
_FEEDBACK_CHARS = 600
_PIVOT_AFTER = 2
_STOP_AFTER = 4
_PLANNED_ROUNDS = 6
# A named score's Pareto column is keyed apart from example ids.
NAMED_PREFIX = "score:"
# A column a candidate has no score for counts as the worst score. Engine
# scores of a minimize run are negative (SKY-750), so 0.0 would beat them.
_MISSING_SCORE = -math.inf


def _shown(score: float) -> str:
    """Write one score for the agent's report, with ``n/a`` for a missing one.

    Args:
        score: The score, or :data:`_MISSING_SCORE`.

    Returns:
        The score to three decimals, or ``n/a``.
    """
    return "n/a" if score == _MISSING_SCORE else f"{score:.3f}"


# The engines see every score on one scale where higher is better (SKY-750).
_SCALE_NOTE = "Scores are on the engine scale: higher is always better, and a score may be negative."
# Mirror protocol.SCORE_DIRECTION_KEY and feedback.LOWER_IS_BETTER_KEY: this module runs in the sandbox
# without Skynet's code. A ``[metric.scores]`` minimize named score carries the marker raw (SKY-775).
_DIRECTION_KEY = "direction"
_MINIMIZE = "minimize"
_LOWER_IS_BETTER_KEY = "Lower is better"
_NEGATED_NOTE = "Lower is better; this column holds the negated value."
# The engine reads a candidate file into memory, so it caps each read at the patch cap.
MAX_CANDIDATE_BYTES = repo_tree.MAX_PATCH_BYTES


def adapt(text: str, edits: list[tuple[str, ...]]) -> str:
    """Apply exact-snippet substitutions, each of which must match exactly once.

    Args:
        text: Verbatim upstream text.
        edits: ``(old, new)`` replacements, or ``(start, end, new)`` spans replaced
            from the start marker through the end marker inclusive.

    Returns:
        The adapted text.

    Raises:
        RuntimeError: When a snippet is absent or ambiguous, which means the
            upstream wording changed under the pin.
    """
    for edit in edits:
        if len(edit) == 2:
            old, new = edit
            if text.count(old) != 1:
                raise RuntimeError(f"Upstream prompt snippet matched {text.count(old)} times: {old[:60]!r}")
            text = text.replace(old, new)
            continue
        start, end, new = edit
        if text.count(start) != 1 or text.count(end) != 1:
            raise RuntimeError(f"Upstream prompt span is not unique: {start[:60]!r} .. {end[:60]!r}")
        head = text.index(start)
        tail = text.index(end) + len(end)
        if tail <= head:
            raise RuntimeError(f"Upstream prompt span is inverted: {start[:60]!r} .. {end[:60]!r}")
        text = text[:head] + new + text[tail:]
    return text


def _plural(count: int, noun: str) -> str:
    """Render ``count`` with ``noun`` pluralized by an ``s``.

    Args:
        count: Number of items.
        noun: Singular noun.

    Returns:
        A phrase such as ``3 candidates`` or ``1 candidate``.
    """
    return f"{count} {noun}{'' if count == 1 else 's'}"


def visible_example_ids(server: EvalServer) -> list[str]:
    """List the training and validation example ids the server exposes.

    Args:
        server: Evaluation server for the current task.

    Returns:
        Example ids in split order; empty for single-candidate tasks.
    """
    return [eid for split in ("train", "val") for eid, _ in server.iter_split(split)]


# Sweep details list the case ids that the sweep filled, so an engine
# that must not rank a partly crashed version can tell it apart (SKY-367).
UNSCORED_CASES_KEY = "unscored_cases"
TEXT_CANDIDATE_KEY = "current_candidate"
# Mirrors protocol.RUN_FAILED_STATUS: guest modules import no app code. The
# status marks a case whose [run] entry failed (SKY-751).
RUN_FAILED_STATUS = "run_failed"


def run_failed(info: Any) -> bool:
    """Tell whether a case's side info marks a failed ``[run]`` entry.

    Args:
        info: The side info the parent sent with the case's score.

    Returns:
        Whether its ``status`` is the run-failed status.
    """
    return isinstance(info, dict) and info.get("status") == RUN_FAILED_STATUS


def fill_unscored(keys: list[str], scores: list[float], infos: list[Any] | None = None) -> list[float]:
    """Give each null case its version's mean over the scored cases in the same batch.

    In the sandbox a null score arrives as negative infinity. Upstream engines
    average a version's cases, so one case that always crashes would make every
    version negative infinity and hide which one is better (SKY-367). A failed
    ``[run]`` entry is the version's own fault, so it gets no fill: that version
    is negative infinity on every case of the batch and never ranks (SKY-751).

    Args:
        keys: The version scored on each case, as a stable key.
        scores: Each case's score, negative infinity for a null case.
        infos: Each case's side info, when known; it tells a failed ``[run]`` entry apart.

    Returns:
        A number for every case: the score, or the same version's scored mean
        for a null case, or negative infinity when the version has no scored
        case or a failed ``[run]`` entry.
    """
    # A scorer's own run_failed status with a real score is not a failed [run] entry.
    failed = {
        key
        for key, score, info in zip(keys, scores, infos or [None] * len(keys), strict=True)
        if not math.isfinite(score) and run_failed(info)
    }
    scored: dict[str, list[float]] = {}
    for key, score in zip(keys, scores, strict=True):
        if math.isfinite(score):
            scored.setdefault(key, []).append(score)
    filled: list[float] = []
    for key, score in zip(keys, scores, strict=True):
        values = scored.get(key)
        if key in failed:
            score = float("-inf")
        elif not math.isfinite(score):
            score = sum(values) / len(values) if values else float("-inf")
        filled.append(score)
    return filled


def _logged(server: EvalServer, candidate: str, score: float) -> bool:
    """Check that the server logged this aggregate score for this candidate.

    Args:
        server: Evaluation server whose ``progress_log`` holds the checkpoints.
        candidate: Candidate text.
        score: Aggregate score to find.

    Returns:
        Whether a progress entry has the candidate's id and this ``val_score``.
    """
    candidate_id = server._candidate_registry.get(candidate)
    return candidate_id is not None and any(
        entry.get("candidate_id") == candidate_id and entry.get("val_score") == score for entry in server.progress_log
    )


def best_aggregate_candidate(server: EvalServer, only: Collection[str] | None = None) -> tuple[str, float] | None:
    """Return the best candidate among the server's logged aggregate checkpoints.

    Dataset ``EvalServer.best_score`` is the best per-example score, not a
    candidate-level aggregate; ``/evaluate_examples`` and the engines log the
    aggregates with candidate ids instead.

    Args:
        server: Evaluation server whose ``progress_log`` holds the checkpoints.
        only: Consider only these candidates, or every candidate when ``None``.

    Returns:
        ``(candidate, score)`` for the highest logged aggregate, or ``None``.
    """
    by_id = {cid: candidate for candidate, cid in server._candidate_registry.items()}
    best: tuple[str, float] | None = None
    for entry in server.progress_log:
        candidate = by_id.get(entry.get("candidate_id"))
        score = entry.get("val_score")
        if candidate is None or not isinstance(score, int | float) or not math.isfinite(score):
            continue
        if only is not None and candidate not in only:
            continue
        if best is None or score > best[1]:
            best = (candidate, float(score))
    return best


class ProposerFailedError(RuntimeError):
    """The proposer CLI failed on its own, so the run cannot continue."""


@dataclass
class ProposerOutcome:
    """One ``claude --print`` invocation's parsed result."""

    session_id: str
    cost_usd: float
    is_error: bool
    text: str
    budget_exhausted: bool
    killed: bool
    returncode: int | None = None
    stderr_tail: str = ""

    def raise_if_failed(self, name: str) -> None:
        """Fail the run when the CLI errored without the engine stopping it or the budget running out.

        Before this, an errored session was treated as a session that found
        nothing, so a CLI that could not start ended the run as a success built
        from the seed alone.

        Args:
            name: Session label used in the message, such as ``round1``.

        Raises:
            ProposerFailedError: When the session failed on its own.
        """
        if not self.is_error or self.killed or self.budget_exhausted:
            return
        detail = self.stderr_tail.strip() or self.text.strip() or "no output"
        raise ProposerFailedError(
            f"The proposer CLI session {name} failed (exit {self.returncode}): {detail[-_FAILURE_TAIL_CHARS:]}"
        )


def _remaining_cost(max_token_cost: float | None, spent: float) -> float | None:
    """Return the proposer spend still allowed, or ``None`` when uncapped.

    Args:
        max_token_cost: Configured proposer cap in USD.
        spent: Summed CLI-reported cost so far.

    Returns:
        Remaining USD, never negative, or ``None``.
    """
    return None if max_token_cost is None else max(0.0, float(max_token_cost) - spent)


def _reached(stop_at_score: float | None, score: float | None) -> bool:
    """Tell whether ``score`` satisfies the configured early-stop threshold.

    Args:
        stop_at_score: Threshold from the run config, or ``None``.
        score: Best score so far, or ``None``.

    Returns:
        ``True`` only when both are set and the threshold is met.
    """
    return stop_at_score is not None and score is not None and score >= stop_at_score


class ScoredThresholdStopper:
    """GEPA stopper that ignores versions with a crashed case.

    GEPA ranks a version by the mean with each null case filled (SKY-367).
    Final selection drops such a version, so its filled mean must not stop
    the run either.
    """

    def __init__(self, threshold: float, crashed: Callable[[Any], bool]) -> None:
        """Bind the threshold and the crash check.

        Args:
            threshold: The run's ``stop_at_score``.
            crashed: Tells whether a GEPA program candidate hit a metric error.
        """
        self.threshold = threshold
        self.crashed = crashed

    def __call__(self, gepa_state: Any) -> bool:
        """Tell whether a version with no crashed case reached the threshold.

        Args:
            gepa_state: GEPA's run state.

        Returns:
            ``True`` once such a version's validation mean meets the threshold.
        """
        pairs = zip(gepa_state.program_candidates, gepa_state.program_full_scores_val_set, strict=False)
        return any(score >= self.threshold for candidate, score in pairs if not self.crashed(candidate))


def unwrap_text_candidate(candidate: Any) -> Any:
    """Return the text of a GEPA text-mode program candidate.

    Args:
        candidate: A GEPA program candidate.

    Returns:
        The text inside a one-key ``current_candidate`` mapping, else ``candidate``.
    """
    if isinstance(candidate, dict) and list(candidate) == [TEXT_CANDIDATE_KEY]:
        return candidate[TEXT_CANDIDATE_KEY]
    return candidate


def task_brief(task: Task, example_ids: list[str]) -> str:
    """Describe the task the way the upstream repositories' READMEs describe theirs.

    Args:
        task: Task being optimized.
        example_ids: Visible example ids, empty for single-candidate tasks.

    Returns:
        Markdown with the objective, background and evaluation scope.
    """
    lines = [f"# {task.name}", ""]
    if task.objective:
        lines += ["## Objective", "", str(task.objective).strip(), ""]
    if task.background:
        lines += ["## Background", "", str(task.background).strip(), ""]
    lines += ["## Evaluation", ""]
    if example_ids:
        lines += [
            f"The evaluator scores a candidate on {_plural(len(example_ids), 'example')} and reports the "
            "average score (higher is better) together with per-example scores, and feedback when the metric "
            "gives it. " + _SCALE_NOTE,
            "",
            "Example ids: " + ", ".join(f"`{eid}`" for eid in example_ids),
            "",
            "The final result is measured afresh on these examples; a change that only helps by special-casing "
            "one of them is not an improvement.",
        ]
    else:
        lines += [
            "The evaluator scores the candidate as a whole and reports a score (higher is better), with feedback "
            "explaining it when the metric gives it. " + _SCALE_NOTE
        ]
    lines += [
        "",
        "The evaluator may also report named scores, each with its own feedback when the metric gives it. "
        "Each named score is a column "
        f"(`{NAMED_PREFIX}<name>`) of the per-example scores and an axis of the Pareto front, so a candidate that "
        "wins on one of them is worth keeping even when its average is lower. A named score where lower is "
        "better holds its negated value in its column, so higher is better in every column.",
    ]
    return "\n".join(lines) + "\n"


@dataclass
class Observation:
    """One evaluator call the research agent made, as the server answered it."""

    candidate: str
    # The candidate's score, the mean over the examples it was scored on.
    score: float
    # Pareto columns: per-example scores, then named scores as ``score:<name>``.
    scores: dict[str, float]
    feedback: dict[str, str]
    full: bool
    round: int


def _feedback_text(info: Any) -> str:
    """Condense one example's evaluator info into a short readable note.

    Args:
        info: The per-example info the scorer returned.

    Returns:
        The feedback string, or a compact JSON rendering, clipped to a readable size.
    """
    if isinstance(info, dict) and isinstance(info.get("feedback"), str):
        text = info["feedback"]
    elif info in (None, {}):
        text = ""
    else:
        text = json.dumps(info, default=str, sort_keys=True)
    return text if len(text) <= _FEEDBACK_CHARS else text[:_FEEDBACK_CHARS] + " …"


def named_score_columns(infos: list[Any]) -> tuple[dict[str, float], dict[str, str]]:
    """Average a scorer's named scores over the examples into Pareto columns.

    Args:
        infos: The scorer's side info for each example scored (one item without examples).

    Returns:
        ``(scores, feedback)`` keyed ``score:<name>``: each name's mean score,
        and its feedback from every example joined into one note. A minimize
        score's column holds the negated mean, so the Pareto front and each
        column's leader keep its lowest raw value.
    """
    lower = minimized_columns(infos)
    collected: dict[str, list[tuple[float, str]]] = {}
    for info in infos:
        raw = info.get("scores") if isinstance(info, dict) else None
        if not isinstance(raw, dict):
            continue
        for name, entry in raw.items():
            value = entry.get("score") if isinstance(entry, dict) else entry
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            note = str(entry.get("feedback") or "") if isinstance(entry, dict) else ""
            collected.setdefault(f"{NAMED_PREFIX}{name}", []).append((float(value), note))
    scores = {
        column: (-1.0 if column in lower else 1.0) * sum(value for value, _ in entries) / len(entries)
        for column, entries in collected.items()
    }
    feedback = {
        column: _feedback_text(
            {
                "feedback": " | ".join(
                    ([_NEGATED_NOTE] if column in lower else []) + [note for _, note in entries if note]
                )
            }
        )
        for column, entries in collected.items()
    }
    return scores, feedback


def minimized_columns(infos: list[Any]) -> set[str]:
    """Find the named-score columns whose scorer entries say lower is better.

    Args:
        infos: The scorer's side info for each example scored.

    Returns:
        The ``score:<name>`` columns of the ``[metric.scores]`` minimize scores.
    """
    return {
        f"{NAMED_PREFIX}{name}"
        for info in infos
        if isinstance(info, dict) and isinstance(info.get("scores"), dict)
        for name, entry in info["scores"].items()
        if isinstance(entry, dict) and entry.get(_DIRECTION_KEY) == _MINIMIZE
    }


def gepa_named_scores(side_info: Any) -> Any:
    """Shape side info for GEPA: numeric named scores for its frontier, their feedback beside them.

    Args:
        side_info: What the scorer returned next to the score.

    Returns:
        A copy whose ``scores`` maps each name to its number, with each named
        score's feedback under ``Feedback per score``; anything else unchanged.
    """
    raw = side_info.get("scores") if isinstance(side_info, dict) else None
    if not isinstance(raw, dict) or not any(isinstance(entry, dict) for entry in raw.values()):
        return side_info
    numbers = {name: entry.get("score") if isinstance(entry, dict) else entry for name, entry in raw.items()}
    notes = {name: entry.get("feedback") for name, entry in raw.items() if isinstance(entry, dict)}
    return {**side_info, "scores": numbers, "Feedback per score": {k: v for k, v in notes.items() if v}}


def record_text(record: Any) -> str:
    """Render one GEPA reflective record: the feedback, then each named score with its own feedback.

    Args:
        record: A record from GEPA's reflective dataset.

    Returns:
        A short readable note.
    """
    if not isinstance(record, dict):
        return _feedback_text(record)
    numbers = record.get("Scores (Higher is Better)")
    notes = record.get("Feedback per score")
    lower = record.get(_LOWER_IS_BETTER_KEY)
    lower = set(lower) if isinstance(lower, list) else set()
    lines = [_feedback_text({"feedback": record["feedback"]}) if isinstance(record.get("feedback"), str) else ""]
    if isinstance(numbers, dict):
        notes = notes if isinstance(notes, dict) else {}
        for name, value in numbers.items():
            note = notes.get(name)
            # GEPA's frontier holds a minimize score negated; the proposer reads the metric's own value.
            if name in lower and isinstance(value, int | float):
                value = -value
            lines.append(
                f"   - {name}: {value}"
                + (" (lower is better)" if name in lower else "")
                + (f" — {_feedback_text({'feedback': note})}" if note else "")
            )
    text = "\n".join(line for line in lines if line)
    return text or _feedback_text(record)


def pareto_front(table: dict[str, dict[str, float]], ranking: dict[str, float]) -> list[str]:
    """Return the candidates no other candidate beats on every column.

    Args:
        table: Per-example and named-score columns of each fully evaluated candidate.
        ranking: Each candidate's overall score, to order the front.

    Returns:
        The non-dominated candidates, highest overall score first.
    """

    def dominates(a: dict[str, float], b: dict[str, float]) -> bool:
        """Tell whether ``a`` is at least as good as ``b`` everywhere and better somewhere.

        Args:
            a: The first candidate's score columns.
            b: The second candidate's score columns.

        Returns:
            ``True`` when ``a`` dominates ``b``.
        """
        return all(a.get(k, _MISSING_SCORE) >= b[k] for k in b) and any(a.get(k, _MISSING_SCORE) > b[k] for k in b)

    front = [c for c, row in table.items() if not any(dominates(other, row) for d, other in table.items() if d != c)]
    return sorted(front, key=lambda c: -ranking.get(c, _mean(table[c])))


def _mean(row: dict[str, float]) -> float:
    """Average a per-example score row.

    Args:
        row: Scores keyed by example id.

    Returns:
        The mean, or 0.0 for an empty row.
    """
    return sum(row.values()) / len(row) if row else 0.0


def repo_rules(repo: dict[str, Any]) -> str:
    """Describe which parts of the repository a version may change.

    Args:
        repo: Repository settings holding ``editable_paths`` and ``readonly_paths``.

    Returns:
        Markdown appended to the task brief.
    """
    editable = ", ".join("the whole repository" if p == "." else f"`{p}`" for p in repo["editable_paths"])
    lines = ["", "## Repository", "", f"You may change: {editable}. Everything else is read-only context."]
    if repo["readonly_paths"]:
        lines += ["", "Submodules and Git LFS files stay as fetched:"]
        lines += [f"- `{path}`" for path in repo["readonly_paths"]]
    return "\n".join(lines) + "\n"


class AutoResearchEngine:
    """Round-based research over a candidate frontier, driven against the evaluation server.

    Each round is a fresh proposer session with an explicit directive the engine
    picks from the evidence so far: survey the seed, exploit a gain, combine two
    frontier candidates that win on different examples, explore the hard
    examples, or pivot after a stall. The engine records every evaluator answer
    itself, so the leaderboard, the per-example Pareto front and the failure
    dossier it hands the agent cannot be edited by the agent. What the agent
    learns carries between rounds in its own ``notebook.md``.
    """

    name = "autoresearch"
    # The scorer that the agent calls, as the failure message names it.
    scorer = "eval.sh"

    def __init__(self, config: OptimizeAnythingConfig) -> None:
        """Pop the engine knobs from the shared config.

        Args:
            config: Cross-engine run configuration.
        """
        engine_config = dict(config.engine_config)
        self.model = str(engine_config.pop("model"))
        self.multi_round = bool(engine_config.pop("ralph", True))
        self.suffix = ".txt"
        self.max_token_cost = config.max_token_cost
        self.stop_at_score = config.stop_at_score
        self.run_dir = Path(config.run_dir or "autoresearch-run").resolve()
        self.work_dir = self.run_dir / "lab"
        self.session_ids: list[str] = []
        self.cost_usd = 0.0
        self.round = 0
        self.directives: list[str] = []
        self.observations: list[Observation] = []
        self.example_ids: list[str] = []
        self._ids: dict[str, str] = {}
        self._lock = threading.Lock()
        self.seed = ""

    def run(self, task: Task, server: EvalServer) -> Result:
        """Run research rounds until the budget, the target score or the evidence says stop.

        Args:
            task: Task with a text seed candidate.
            server: Evaluation server the agent's ``eval.sh`` calls.

        Returns:
            The best candidate the server actually scored.

        Raises:
            RuntimeError: When the agent finished without scoring any candidate.
            ProposerFailedError: When a round's CLI session failed on its own.
        """
        self.example_ids = visible_example_ids(server)
        self.seed = seed_as_text(task.seed_candidate) if task.seed_candidate is not None else ""
        self._layout(task, server)
        restore = self._record(server)
        try:
            stale = 0
            improved = False
            while True:
                remaining = _remaining_cost(self.max_token_cost, self.cost_usd)
                if remaining is not None and remaining <= 0 and self.round:
                    break
                self.round += 1
                directive = self._directive(stale, improved)
                self.directives.append(directive)
                before = self._leader_score()
                evals_before = server.budget.used
                self._write_state(server, directive)
                outcome = self._session(server, directive, max_budget_usd=remaining)
                self.cost_usd += outcome.cost_usd
                self.session_ids.append(outcome.session_id)
                outcome.raise_if_failed(f"round{self.round}")
                after = self._leader_score()
                improved = after is not None and (before is None or after > before)
                stale = 0 if improved else stale + 1
                if not self.multi_round or self._done(server, outcome, evals_before, stale):
                    break
        finally:
            restore()
        return self._result(task, server)

    def incumbent(self, server: EvalServer) -> tuple[str, float] | None:
        """Return the best server-verified candidate so far.

        Args:
            server: Evaluation server with the run's evidence.

        Returns:
            ``(candidate, score)`` or ``None`` before any evaluation.
        """
        if server.task.has_dataset:
            # A version with a crashed case logs a filled mean (SKY-367), so the
            # fully scored sweeps rank first, then the seed, then the rest. A
            # crashed re-sweep of a ranked version can log a higher filled mean,
            # so the ranked score itself must be the logged one.
            ranking = sorted(self._ranking().items(), key=lambda item: -item[1])
            for candidate, score in ranking:
                if math.isfinite(score) and _logged(server, candidate, score):
                    return candidate, score
            return best_aggregate_candidate(server, only={self.seed}) or best_aggregate_candidate(server)
        if server.best_candidate is None or server.best_score is None:
            return None
        return str(server.best_candidate), float(server.best_score)

    def process_result(self, result: Result, output_dir: str | Path) -> None:
        """Write the final candidate, the notebook and run metadata beside the evaluator artifacts.

        Args:
            result: Result returned by ``run``.
            output_dir: Evaluator output directory.
        """
        target = Path(output_dir) / self.name
        target.mkdir(parents=True, exist_ok=True)
        (target / f"best_candidate{self.suffix}").write_text(result.best_candidate, encoding="utf-8")
        (target / "metadata.json").write_text(json.dumps(result.metadata, indent=2, default=str), encoding="utf-8")
        notebook = self.work_dir / "notebook.md"
        if notebook.is_file():
            shutil.copyfile(notebook, target / "notebook.md")

    def _record(self, server: EvalServer) -> Callable[[], None]:
        """Capture every evaluator answer the agent receives, per example.

        The server's own logs keep only aggregates, and a file the agent writes
        could be edited, so the engine wraps the scoring entry point the HTTP
        handler calls.

        Args:
            server: Evaluation server to observe.

        Returns:
            A function that removes the wrapper.
        """
        visible = set(self.example_ids)
        if server.task.has_dataset:
            original = server.evaluate_examples

            def evaluate_examples(candidate: str, example_ids: Any = None, split: Any = None) -> Any:
                """Score through the server, then log the per-example answer.

                Args:
                    candidate: The candidate text.
                    example_ids: The examples to score; all of them when ``None``.
                    split: The dataset split.

                Returns:
                    The server's score and side information.
                """
                score, info = original(candidate, example_ids=example_ids, split=split)
                scores = {str(k): float(v) for k, v in (info.get("scores") or {}).items()}
                feedback = {str(k): _feedback_text(v) for k, v in (info.get("infos") or {}).items()}
                for eid, error in (info.get("errors") or {}).items():
                    feedback[str(eid)] = _feedback_text(f"error: {error}")
                # A crashed case gets the version's mean as a filled score (SKY-367). That mean must not
                # rank or stop the run, so the observation does not count as a full-split score.
                full = set(scores) == visible and not info.get(UNSCORED_CASES_KEY)
                mean = _mean(scores)
                named, named_feedback = named_score_columns(list((info.get("infos") or {}).values()))
                scores.update(named)
                feedback.update(named_feedback)
                self._observe(Observation(candidate, mean, scores, feedback, full, self.round))
                return score, info

            server.evaluate_examples = evaluate_examples  # type: ignore[method-assign]
            return lambda: delattr(server, "evaluate_examples")
        original_single = server.evaluate

        def evaluate(candidate: str, example: Any = None, **kwargs: Any) -> Any:
            """Score through the server, then log the whole-candidate answer.

            Args:
                candidate: The candidate text.
                example: The example to score.
                **kwargs: Other server arguments.

            Returns:
                The server's score and side information.
            """
            score, info = original_single(candidate, example, **kwargs)
            # Upstream checkpoints only dataset sweeps; without one the run
            # view would never see a version, so each answer is its checkpoint.
            if math.isfinite(float(score)):
                server.log_progress(float(score), candidate=candidate)
            named, named_feedback = named_score_columns([info])
            # Without examples the named scores are the Pareto axes; the score
            # alone is one when the scorer names none.
            columns = named or {"_single": float(score)}
            feedback = {"_single": _feedback_text(info), **named_feedback}
            self._observe(Observation(candidate, float(score), columns, feedback, True, self.round))
            return score, info

        server.evaluate = evaluate  # type: ignore[method-assign]
        return lambda: delattr(server, "evaluate")

    def _observe(self, observation: Observation) -> None:
        """Store one observation and archive a newly fully evaluated candidate.

        Args:
            observation: The evaluator answer.
        """
        with self._lock:
            self.observations.append(observation)
            if not observation.full or observation.candidate in self._ids:
                return
            cid = f"c{len(self._ids) + 1:03d}"
            self._ids[observation.candidate] = cid
            (self.work_dir / "archive" / f"{cid}{self.suffix}").write_text(observation.candidate, encoding="utf-8")
            with (self.work_dir / "archive" / "index.tsv").open("a", encoding="utf-8") as index:
                index.write(f"{cid}\t{observation.score:.6f}\t{observation.round}\n")

    def _table(self) -> dict[str, dict[str, float]]:
        """Per-example and named-score columns of every fully evaluated candidate, latest answer winning.

        Returns:
            Rows keyed by candidate text.
        """
        with self._lock:
            return {o.candidate: o.scores for o in self.observations if o.full}

    def _ranking(self) -> dict[str, float]:
        """Overall score of every fully evaluated candidate, latest answer winning.

        Returns:
            Scores keyed by candidate text.
        """
        with self._lock:
            return {o.candidate: o.score for o in self.observations if o.full}

    def _columns(self, table: dict[str, dict[str, float]]) -> list[str]:
        """List the Pareto columns worth showing: examples, then named scores.

        Args:
            table: Per-example and named-score columns of fully evaluated candidates.

        Returns:
            Column ids in first-seen order, without the single-score placeholder.
        """
        columns = list(self.example_ids)
        for row in table.values():
            columns += [column for column in row if column not in columns and column != "_single"]
        return columns

    def _leader_score(self) -> float | None:
        """Return the best overall score among fully evaluated candidates.

        Returns:
            The score, or ``None`` before any full evaluation.
        """
        return max(self._ranking().values(), default=None)

    def _directive(self, stale: int, improved: bool) -> str:
        """Pick this round's research directive from the evidence so far.

        Args:
            stale: Consecutive rounds that did not raise the leader's score.
            improved: Whether the previous round raised it.

        Returns:
            One of ``survey``, ``pivot``, ``combine``, ``exploit`` or ``explore``.
        """
        if self.round == 1 or not self._table():
            return "survey"
        if stale >= _PIVOT_AFTER:
            return "pivot"
        if self._partner() is not None and self.directives[-1] != "combine":
            return "combine"
        return "exploit" if improved else "explore"

    def _partner(self) -> tuple[str, list[str]] | None:
        """Find the frontier candidate that most complements the leader.

        Returns:
            ``(candidate, examples it beats the leader on)``, or ``None`` when no
            frontier member wins anywhere the leader loses.
        """
        table = self._table()
        front = pareto_front(table, self._ranking())
        if len(front) < 2:
            return None
        leader = table[front[0]]
        best: tuple[str, list[str]] | None = None
        for candidate in front[1:]:
            wins = [eid for eid, score in table[candidate].items() if score > leader.get(eid, _MISSING_SCORE)]
            if wins and (best is None or len(wins) > len(best[1])):
                best = (candidate, wins)
        return best

    def _round_quota(self, server: EvalServer) -> int | None:
        """Spread the remaining evaluation budget over the planned rounds.

        Args:
            server: Evaluation server with the budget state.

        Returns:
            Evaluation units this round may spend, or ``None`` when uncapped.
        """
        remaining = server.budget.remaining
        if remaining is None:
            return None
        if not self.multi_round:
            return remaining
        pool = max(1, len(self.example_ids))
        rounds_left = max(1, _PLANNED_ROUNDS - self.round + 1)
        return min(remaining, max(pool, -(-remaining // rounds_left)))

    def _layout(self, task: Task, server: EvalServer) -> None:
        """Create the lab directory the brief describes.

        Args:
            task: Task providing the seed and description.
            server: Evaluation server of the run; the lab layout does not use it.
        """
        if self.work_dir.exists():
            shutil.rmtree(self.work_dir)
        for sub in ("archive", "frontier", "work"):
            (self.work_dir / sub).mkdir(parents=True)
        (self.work_dir / "work" / "seed.txt").write_text(seed_as_text(task.seed_candidate), encoding="utf-8")
        (self.work_dir / "TASK.md").write_text(task_brief(task, self.example_ids), encoding="utf-8")
        (self.work_dir / "BRIEF.md").write_text(self._brief(), encoding="utf-8")
        (self.work_dir / "notebook.md").write_text(
            "# Research notebook\n\nOne section per round: hypotheses, experiments, outcomes, conclusions.\n",
            encoding="utf-8",
        )
        (self.work_dir / "archive" / "index.tsv").write_text("id\tscore\tround\n", encoding="utf-8")

    def _brief(self) -> str:
        """Write the standing research method every round follows.

        Returns:
            The ``BRIEF.md`` text.
        """
        probe = (
            "- `./eval.sh <file> <example_id> [<example_id> ...]` is a **probe**: it scores the file on just those "
            "examples and costs one unit per example. Probes are for checking whether a change moves the examples "
            "it targets; they never enter the leaderboard.\n"
            if self.example_ids
            else ""
        )
        full = (
            "one unit per visible example (see `TASK.md`)"
            if self.example_ids
            else "one unit, since the evaluator scores the candidate as a whole"
        )
        return (
            "# Research brief\n\n"
            "You are running one round of a multi-round research effort to improve a text candidate against a "
            "fixed evaluator. `TASK.md` says what the candidate is for and how it is judged. Higher scores are "
            "better.\n\n"
            "## Files\n\n"
            "- `TASK.md`, `BRIEF.md`, `STATE.md`, `eval.sh`, `frontier/` and `archive/` are maintained by the "
            "engine. Read them; never edit them.\n"
            "- `STATE.md` is rewritten before every round: the leaderboard, the Pareto frontier of candidates "
            "that win on different examples, the failure dossier, this round's **directive** and your "
            "evaluation allowance.\n"
            "- `frontier/<id>.txt` holds the current frontier candidates; `archive/<id>.txt` holds every candidate "
            "that ever received a full evaluation, with scores in `archive/index.tsv`.\n"
            "- `work/` is yours: write every new candidate there. `work/seed.txt` is the starting candidate.\n"
            "- `notebook.md` is yours and is the only memory that survives between rounds. Later rounds, "
            "possibly a different session of you, depend on it.\n\n"
            "## Evaluating\n\n"
            f"- `./eval.sh <file>` is a **full evaluation**: it costs {full} and is the only way a candidate "
            "enters the leaderboard.\n"
            f"{probe}"
            f"- If `eval.sh` prints `{BUDGET_EXHAUSTED_MARKER}`, the budget is spent: write up the notebook and end "
            "the session.\n"
            "- Never score the same text twice; every call spends budget.\n\n"
            "## Method for a round\n\n"
            "1. **Orient.** Read `STATE.md`, then `notebook.md`. Do not rerun a hypothesis the notebook already "
            "refuted unless you have a new reason, and say what the reason is.\n"
            "2. **Diagnose.** Study the failure dossier and the evaluator feedback. Name concrete failure modes, "
            "each tied to the examples that show it.\n"
            "3. **Hypothesize.** Under a `## Round N` heading in `notebook.md`, write two to four falsifiable "
            "hypotheses. For each: the change, why it should help, and which examples it should move.\n"
            "4. **Experiment.** Test one hypothesis per candidate: copy a frontier candidate into `work/`, make "
            "one focused change, and evaluate it. Write the hypothesis down before you evaluate, and the result "
            "right after.\n"
            "5. **Conclude.** Mark each hypothesis confirmed, refuted or inconclusive, with the evidence. Record "
            "what you learned about the task, not just the number.\n"
            "6. **Consolidate.** Stack the confirmed changes into one candidate and give it a full evaluation "
            "before the round's allowance runs out.\n\n"
            "## Standards\n\n"
            "- Follow the round's directive in `STATE.md`; it is chosen from the evidence of earlier rounds.\n"
            "- Keep every candidate valid for `TASK.md`. The final result is measured afresh, so a change that only helps "
            "because it names or special-cases a visible example is not an improvement.\n"
            "- Between two candidates with the same score, the shorter and simpler one is better. A change that "
            "deletes text and keeps the score is a win.\n"
            "- There is no human to ask. End the session once the allowance is spent or the directive is done; "
            "the engine starts the next round with fresh evidence.\n"
        )

    def _write_state(self, server: EvalServer, directive: str) -> None:
        """Refresh ``STATE.md`` and ``frontier/`` for the coming round.

        Args:
            server: Evaluation server with the budget state.
            directive: This round's directive.
        """
        table = self._table()
        ranking = self._ranking()
        front = pareto_front(table, ranking)[:_FRONTIER_SIZE]
        frontier_dir = self.work_dir / "frontier"
        for stale_file in frontier_dir.iterdir():
            stale_file.unlink()
        for candidate in front:
            (frontier_dir / f"{self._ids[candidate]}{self.suffix}").write_text(candidate, encoding="utf-8")
        quota = self._round_quota(server)
        remaining = server.budget.remaining
        lines = [f"# Round {self.round}", "", "## Directive", "", self._directive_text(directive, table, front), ""]
        lines += ["## Budget", ""]
        lines.append(
            "- Evaluations: unlimited by count; stop when the directive is done."
            if remaining is None
            else f"- This round may spend {_plural(quota or 0, 'evaluation unit')} of the {remaining} left."
        )
        if self.max_token_cost is not None:
            left = max(0.0, float(self.max_token_cost) - self.cost_usd)
            lines.append(f"- Your own model spend left for the run: ${left:.2f}.")
        lines += ["", "## Leaderboard", ""]
        if table:
            ranked = sorted(table, key=lambda c: -ranking[c])[:_LEADERBOARD_SIZE]
            lines += ["| id | score | on frontier |", "| --- | --- | --- |"]
            lines += [f"| {self._ids[c]} | {ranking[c]:.4f} | {'yes' if c in front else ''} |" for c in ranked]
        else:
            lines.append("Nothing has been fully evaluated yet.")
        columns = self._columns(table)
        if table and columns:
            # named_score_columns marks a negated column's feedback, so the agent learns which columns flipped.
            with self._lock:
                lower = {
                    column
                    for o in self.observations
                    for column, note in o.feedback.items()
                    if note.startswith(_NEGATED_NOTE)
                }
            lines += ["", "## Per-example and named scores on the frontier", ""]
            lines += ["| column | " + " | ".join(self._ids[c] for c in front) + " |"]
            lines += ["| --- " * (len(front) + 1) + "|"]
            for column in columns:
                cells = " | ".join(_shown(table[c].get(column, _MISSING_SCORE)) for c in front)
                label = f"`{column}` (lower is better, negated)" if column in lower else f"`{column}`"
                lines.append(f"| {label} | {cells} |")
        lines += ["", "## Failure dossier", ""]
        lines += self._dossier(table, front)
        (self.work_dir / "STATE.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _directive_text(self, directive: str, table: dict[str, dict[str, float]], front: list[str]) -> str:
        """Spell out what this round should do.

        Args:
            directive: The chosen directive.
            table: Per-example scores of fully evaluated candidates.
            front: Current frontier, leader first.

        Returns:
            Markdown for the directive section.
        """
        leader = self._ids[front[0]] if front else "the seed"
        if directive == "survey":
            return (
                "**Survey.** First give `work/seed.txt` a full evaluation as-is to anchor the baseline. Then map the "
                "failure modes across examples and test your most promising hypotheses."
            )
        if directive == "exploit":
            return (
                f"**Exploit.** The last round raised the leader to `{leader}`. Push further along the direction that "
                "worked, and run at least one ablation that removes a recent addition to check it earns its place."
            )
        if directive == "combine":
            partner = self._partner()
            if partner is not None:
                wins = ", ".join(f"`{eid}`" for eid in partner[1][:_DOSSIER_EXAMPLES])
                return (
                    f"**Combine.** `{self._ids[partner[0]]}` beats the leader `{leader}` on {wins}. Find which parts "
                    "of it cause those wins and graft them into the leader without losing the leader's own wins."
                )
        if directive == "pivot":
            angle = "rewrite the candidate from a different angle"
            return (
                f"**Pivot.** {_PIVOT_AFTER} rounds in a row did not beat `{leader}`: small edits have stalled. Make a "
                f"structural change: {angle}, or start from a frontier member other than the leader. Keep what the "
                "notebook confirmed and drop what it refuted."
            )
        return (
            f"**Explore.** The last round did not beat `{leader}`. Aim new hypotheses at the hard examples in the "
            "failure dossier, which no candidate handles well yet."
        )

    def _dossier(self, table: dict[str, dict[str, float]], front: list[str]) -> list[str]:
        """Describe where the leader fails, with the evaluator's own words.

        Args:
            table: Per-example scores of fully evaluated candidates.
            front: Current frontier, leader first.

        Returns:
            Markdown lines.
        """
        if not front:
            return ["No evidence yet."]
        leader = front[0]
        with self._lock:
            feedback = next((o.feedback for o in reversed(self.observations) if o.full and o.candidate == leader), {})
        columns = self._columns(table)
        lines: list[str] = []
        if not self.example_ids:
            note = feedback.get("_single") or "(no feedback)"
            lines += [f"Leader `{self._ids[leader]}` feedback:", "", "```", note, "```"]
            if not columns:
                return lines
            lines.append("")
        best_anywhere = {column: max(row.get(column, _MISSING_SCORE) for row in table.values()) for column in columns}
        hard = sorted(columns, key=lambda column: best_anywhere[column])[:_DOSSIER_EXAMPLES]
        weakest = sorted(columns, key=lambda column: table[leader].get(column, _MISSING_SCORE))[:_DOSSIER_EXAMPLES]
        lines += [
            "Hardest examples and named scores (best score any candidate reached): "
            + ", ".join(f"`{column}` {_shown(best_anywhere[column])}" for column in hard),
            "",
            f"Leader `{self._ids[leader]}` where it is weakest:",
            "",
        ]
        for eid in weakest:
            note = feedback.get(eid) or "(no feedback)"
            lines += [f"- `{eid}` scored {_shown(table[leader].get(eid, _MISSING_SCORE))}: {note}"]
        return lines

    def _round_prompt(self, directive: str) -> str:
        """Write the prompt that starts one round's agent session.

        Args:
            directive: This round's directive.

        Returns:
            The prompt text.
        """
        return (
            f"This is round {self.round} ({directive}). Read `BRIEF.md`, then `STATE.md`, then `notebook.md` in this "
            "directory, and carry out the round as the brief describes. Record everything in `notebook.md`."
        )

    def _done(self, server: EvalServer, outcome: ProposerOutcome, evals_before: int, stale: int) -> bool:
        """Decide whether another round is worth starting.

        Args:
            server: Evaluation server with the budget state.
            outcome: The round that just ended.
            evals_before: Evaluations used before that round started.
            stale: Consecutive rounds without a better leader.

        Returns:
            ``True`` when budget, threshold, a wedged agent or a spent pivot ends the run.
        """
        remaining = server.budget.remaining
        return (
            outcome.budget_exhausted
            or (remaining is not None and remaining <= 0)
            or _reached(self.stop_at_score, self._leader_score())
            or server.budget.used == evals_before
            or stale >= _STOP_AFTER
        )

    def _result(self, task: Task, server: EvalServer) -> Result:
        """Build the result from server evidence only.

        Args:
            task: Task being optimized.
            server: Evaluation server with the run's evidence.

        Returns:
            The verified best candidate.

        Raises:
            RuntimeError: When nothing was ever scored.
        """
        best = self.incumbent(server)
        if best is None:
            raise RuntimeError(f"The research agent finished without scoring any candidate through {self.scorer}.")
        candidate, score = best
        table = self._table()
        ranking = self._ranking()
        return Result(
            best_candidate=candidate,
            best_score=score,
            total_evals=server.budget.used,
            eval_log=list(server.eval_log),
            metadata={
                "engine": self.name,
                "engine_version": AUTORESEARCH_VERSION,
                "rounds": self.round,
                "directives": list(self.directives),
                "session_ids": list(self.session_ids),
                "proposer_cost_usd": round(self.cost_usd, 6),
                "candidates_evaluated": len(table),
                "frontier": [{"id": self._ids[c], "score": round(ranking[c], 6)} for c in pareto_front(table, ranking)],
                "work_dir": str(self.work_dir),
                "seed_len": len(seed_as_text(task.seed_candidate)),
            },
        )
