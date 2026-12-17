"""Serve the optimizer SDK steps of one run inside the worker (SKY-1295).

An optimizer program is a function ``optimize(sdk)``, as in the openascent optimizer SDK (SKY-1294). It asks for
work only through six steps, each with the openascent wire shapes:

- ``edit``: the Proposer makes one candidate for each item. Reflection is part of the Proposer.
- ``run``: a candidate runs on one case for each item.
- ``eval``: the metric scores one run for each item.
- ``history``, ``memory`` and ``log``: what the run did, notes that a program keeps, and log events.

A program sees only ids. The runner keeps the value of each candidate id: the text or parts of a text run, or the
tree of a repository run. ``sdk.input`` names the baseline candidate, the case counts, the budget and the direction.

Skynet's scorer runs a candidate and its metric as one scorer call, so ``run`` makes that call through the run's
eval server and ``eval`` gives the kept score of the run. Scores are the metric's own scores: a program reads
``direction`` to know which way is better.

The runner answers the items of a call one after another, so each step's place in the step log does not depend on
thread timing. On the worker engine loop every model call, command and score of an item commits its own steps, and a
restarted run replays them with no new model call and no new box (SKY-719). :class:`SdkJournal` answers a call id
that comes again in the same process.

An item that fails gets ``{"error": <text>}``, as the wire protocol says. A stop of the run (budget spent, loop
stopped) is no item failure: it leaves the program, and the run stops.

:class:`ProgramEngine` gives a program the :class:`Engine` shape, so the registry, Auto and the loop host run a
program the same way.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import posixpath
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from openascent.optimize import HISTORY_STEPS, MEMORY_OPS, call_id

from ....billing.usage_tags import usage_scope
from ....exceptions import ServiceError
from ....models.blackbox import UNCAPPED_PLAN_RUNS
from ....sandbox.trees import BoxFailureError, TreeRejectedError
from ....storage.step_log_store import OBJECT_ID
from ..budget_stop import BudgetReached
from .feedback import FEEDBACK_KEY, SCORES_KEY, emit_candidate, emit_scorer_feedback, scorer_feedback_text
from .harness_bridge import hashed_kind
from .protocol import (
    METRIC_ERROR,
    RUN_FAILED_STATUS,
    BudgetExhaustedError,
    Candidate,
    EngineContext,
    EvalServer,
    RepoSeed,
    Result,
    SideInfo,
    Task,
    candidate_key,
    is_run_failed,
    step_entry_refusal,
)
from .repo_tree import EXPLOITS_DIR, inside, is_bytecode_cache, patch_paths, with_git_headers
from .repo_workspace import GIT
from .sdk_journal import SdkJournal

logger = logging.getLogger(__name__)

PROGRESS_SDK_LOG = "sdk_log"
# A path rule can name thousands of paths (for example every LFS file as read-only), so the Proposer's brief lists a
# few of each rule's paths and counts the rest. Paths have no length bound, so each list also stops at a byte budget.
_MAX_PATHS = 50
_MAX_PATH_BYTES = 8_000
# The seed patch's file while a box applies it; the box command removes it again.
_SEED_PATCH = ".skynet-seed.patch"
# Program notes and log fields are small JSON; a larger value is refused, so no program fills the worker's memory.
MAX_NOTE_BYTES = 64_000
MAX_NOTES_BYTES = 4_000_000
_SPLITS = ("train", "val")
_STEPS = ("edit", "run", "eval", "history", "memory", "log")
_FENCE = re.compile(r"```[^\n`]*\n(.*?)```", re.DOTALL)


class OptimizerSdk(Protocol):
    """The SDK an optimizer program calls; :class:`openascent.Sdk` has the same shape."""

    input: Any

    def edit(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Ask the Proposer for one new candidate for each item."""
        ...

    def run(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Run a candidate on one case for each item."""
        ...

    def eval(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Score one run with the metric for each item."""
        ...

    def history(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Read events of edit, run and eval calls."""
        ...

    def memory(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Read and write the program's notes."""
        ...

    def log(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Send log events."""
        ...


Program = Callable[[OptimizerSdk], Any]


class SdkItemError(ValueError):
    """Report one item that the runner cannot answer; the item gets ``{"error": <text>}``."""


def candidate_id(value: Candidate) -> str:
    """Return the id of a candidate value: equal values get equal ids.

    Args:
        value: The text, parts or tree id.

    Returns:
        ``c`` and 16 hex characters of the value's SHA-256.
    """
    return "c" + hashlib.sha256(candidate_key(value).encode()).hexdigest()[:16]


class StepRunner:
    """Answer the optimizer steps of one run from its task, eval server and engine context."""

    def __init__(
        self, task: Task, server: EvalServer, ctx: EngineContext, *, input_extra: Mapping[str, Any] | None = None
    ) -> None:
        """Bind the runner to one run, and register the run's baseline.

        Args:
            task: The starting point, goal and cases.
            server: The budgeted scorer; every ``run`` item goes through it.
            ctx: The run's Proposer, box calls and progress sink.
            input_extra: More keys for the program's input, such as a program's settings.

        Raises:
            ServiceError: When a repository seed is neither a tree of the run nor a patch that applies.
        """
        self.task = task
        self.server = server
        self.ctx = ctx
        self.journal = SdkJournal()
        self.values: dict[str, Candidate] = {}
        self._parents: dict[str, str | None] = {}
        # The frontend orders versions by number, and the run record keys a version's calls by it, so each
        # candidate gets the next number when it is first made; an edit that makes no new candidate leaves a gap.
        self._numbers: dict[str, int] = {}
        self._next_number = 0
        self._runs: dict[str, dict[str, Any]] = {}
        self._scores: dict[tuple[str, str], dict[int, float | None]] = {}
        # The mean of each split that scored every case of a candidate; ``None`` when a case failed.
        self._completed: dict[str, dict[str, float | None]] = {}
        self._announced: dict[str, int] = {}
        self._note_sizes: dict[str, int] = {}
        self.events: list[dict[str, Any]] = []
        self.notes: dict[str, Any] = {}
        self.repo = ctx.proposer is not None and ctx.repo_seed is not None
        # A text run's Proposer spend is the model's cost since this run started, as the old GEPA engine measured it.
        # Auto's parallel text lanes share one model, so a lane also counts the other lanes' spend in that time.
        self._lm_cost_start = _model_cost(ctx)
        # A text run with no starting point edits from empty text, so every program has a parent for its first edit;
        # the empty text is never the run's result unless it scored.
        self.seedless = not self.repo and task.seed_candidate is None
        self.baseline = self._register(_start_tree(task, ctx) if self.repo else task.seed_candidate or "", None)
        self.input: dict[str, Any] = {
            "baseline": self.baseline,
            "cases": len(task.cases),
            "val_cases": len(task.valset),
            # With no scorer-run cap the server's ceiling is only a bound, so a program plans its phases with a
            # planned size, and the spending budget stops the run (SKY-1032).
            "budget": {
                "evals": server.remaining,
                "planned": min(server.remaining, UNCAPPED_PLAN_RUNS) if server.uncapped else server.remaining,
            },
            "direction": "minimize" if server.minimizes else "maximize",
            "stop_at_score": ctx.stop_at_score,
            "repository": self.repo,
            **dict(input_extra or {}),
        }

    def handle(self, step: str, key: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Answer one step call: one result for each item, in item order.

        Args:
            step: The step name.
            key: The call id.
            items: The items.

        Returns:
            The results.

        Raises:
            SdkItemError: When the step is unknown.
            SdkCallDivergedError: When the call id finished before with other items.
        """
        if step not in _STEPS:
            raise SdkItemError(f"There is no step {step!r}.")
        work: Callable[[dict[str, Any]], dict[str, Any]] = getattr(self, f"_{step}")

        def answer() -> list[dict[str, Any]]:
            """Answer each item, and record the history events.

            Returns:
                The results.
            """
            results = [self._safe(work, item) for item in items]
            if step in HISTORY_STEPS:
                for item, result in zip(items, results, strict=True):
                    self.events.append(
                        {
                            "index": len(self.events),
                            "run_id": self.ctx.log_owner or "",
                            "step": step,
                            "call_id": key,
                            "item": item,
                            "result": result,
                        }
                    )
            return results

        return self.journal.call(key, step, items, answer)

    def value(self, candidate: Any) -> Candidate:
        """Return the value of a candidate id.

        Args:
            candidate: The id.

        Returns:
            The text, parts or tree.

        Raises:
            SdkItemError: When the id is unknown.
        """
        if not isinstance(candidate, str) or candidate not in self.values:
            raise SdkItemError(f"There is no candidate {candidate!r}.")
        return self.values[candidate]

    def _safe(self, work: Callable[[dict[str, Any]], dict[str, Any]], item: dict[str, Any]) -> dict[str, Any]:
        """Answer one item, and turn an item failure into an error result.

        Args:
            work: The step's item function.
            item: The item.

        Returns:
            The result, or ``{"error": <text>}``.
        """
        try:
            return work(item)
        except SdkItemError as error:
            return {"error": str(error)}

    def _register(self, value: Candidate, parent: str | None) -> str:
        """Keep a candidate value under its id.

        Args:
            value: The text, parts or tree.
            parent: The candidate it came from.

        Returns:
            The id.
        """
        key = candidate_id(value)
        if key not in self.values:
            self.values[key] = value
            self._parents[key] = parent
            self._numbers[key] = self._next_number
        self._next_number = max(self._next_number, self._numbers[key] + 1)
        return key

    def _edit(self, item: dict[str, Any]) -> dict[str, Any]:
        """Make one candidate with the Proposer.

        Args:
            item: ``{"parents": [<id>, ...], "instruction": <text>, "context": <any>, "session": <label>}``.

        Returns:
            ``{"candidate": <id>, "summary": <text>, "unchanged": <bool>}``; ``unchanged`` is true when the Proposer
            gave the first parent back.

        Raises:
            SdkItemError: When the parents or the instruction are not valid, or a text reply cannot be read.
        """
        parents = item.get("parents")
        if not isinstance(parents, list) or not parents:
            raise SdkItemError("parents must name at least one candidate.")
        values = [self.value(name) for name in parents]
        instruction = item.get("instruction") or ""
        if not isinstance(instruction, str):
            raise SdkItemError("instruction must be text.")
        brief = self._brief(values, instruction, item.get("context"))
        number = self._next_number
        # A model call is keyed by the number of the candidate it makes.
        self._next_number += 1
        if self.repo:
            session = item.get("session")
            with usage_scope(candidate=str(number)):
                made: Candidate = self.ctx.propose(
                    brief, str(values[0]), session=None if session is None else str(session)
                )
            if made != values[0] and self.ctx.tree_entries is not None:
                before, after = (_source_entries(self.ctx, str(tree)) for tree in (values[0], made))
                if before == after:
                    # Bytecode alone is no new version: the scored patch leaves it out.
                    made = values[0]
                elif (refusal := _rule_refusal(self.ctx, before, after)) is not None:
                    # A step that breaks a path rule gives no version, so no scorer run is paid for it.
                    logger.info("A Proposer step broke the editing rules: %s", refusal)
                    raise SdkItemError(f"The edit broke the editing rules: {refusal}")
        else:
            if self.ctx.check_budget is not None:
                self.ctx.check_budget()
            with usage_scope(candidate=str(number)):
                reply = self.ctx.reflection_lm([{"role": "user", "content": brief}])
            if self.ctx.check_budget is not None:
                self.ctx.check_budget()
            made = _parse_reply(reply, values[0])
        if candidate_id(made) not in self.values:
            self._next_number = number
        key = self._register(made, parents[0])
        unchanged = key == parents[0]
        answer: dict[str, Any] = {
            "candidate": key,
            "summary": "unchanged" if unchanged else "new version",
            "unchanged": unchanged,
        }
        if self.ctx.proposer_token_budget_usd is not None:
            # A program with a Proposer cost limit, such as GEPA's reflection cost stopper, reads the spend of its
            # session; an Auto lane stops at its share of the Proposer budget (SKY-1093).
            session = item.get("session")
            answer["session_cost_usd"] = (
                self.ctx.propose_cost_usd(None if session is None else str(session))
                if self.repo
                else _model_cost(self.ctx) - self._lm_cost_start
            )
        return answer

    def _run(self, item: dict[str, Any]) -> dict[str, Any]:
        """Run one candidate on one case: one scorer call through the eval server.

        Args:
            item: ``{"candidate": <id>, "case": <index>, "split": "train" | "val"}``; with no cases, no case.

        Returns:
            ``{"run": <id>, "output": <feedback text>, "elapsed_s": 0.0}``.

        Raises:
            SdkItemError: When the candidate, the split or the case does not exist.
        """
        candidate = item.get("candidate")
        value = self.value(candidate)
        split = item.get("split", "train")
        if split not in _SPLITS:
            raise SdkItemError(f"Unknown split {split!r}; use train or val.")
        cases = self.task.cases if split == "train" else self.task.valset
        case = item.get("case")
        if case is None and cases:
            raise SdkItemError("This run has cases: a run item needs a case index.")
        if case is not None and (isinstance(case, bool) or not isinstance(case, int) or not 0 <= case < len(cases)):
            raise SdkItemError(f"case must be an index from 0 to {len(cases) - 1}.")
        number = self._numbers[str(candidate)]
        if self.ctx.check_budget is not None:
            self.ctx.check_budget()
        # The baseline comes from no edit, so its calls stay run-wide.
        with usage_scope(candidate=None if candidate == self.baseline else str(number)):
            score, side_info = self.server.evaluate(value, None if case is None else cases[case])
        if self.ctx.check_budget is not None:
            self.ctx.check_budget()
        # The display id of a case is its index in the train cases and then the validation cases, so the tree drawer
        # pairs the scorer's notes with the case's score cell.
        shown = "?" if case is None else str(case if split == "train" else len(self.task.cases) + case)
        emit_scorer_feedback(
            self.ctx.progress_callback,
            example_id=shown,
            score=score,
            side_info=side_info,
            iteration=None if candidate == self.baseline else number,
        )
        key = f"r{len(self._runs) + 1}"
        self._runs[key] = {"score": score, "side_info": side_info}
        self._scored(str(candidate), split, 0 if case is None else case, score)
        return {"run": key, "output": scorer_feedback_text(side_info), "elapsed_s": 0.0}

    def _eval(self, item: dict[str, Any]) -> dict[str, Any]:
        """Give the metric's answer for one run.

        Args:
            item: ``{"run": <id>}``.

        Returns:
            ``{"score", "feedback", "scores"}`` with the metric's own score. A run with no score gets
            ``{"error": <text>, "status": <status>}``; the status tells a failed ``[run]`` entry (``run_failed``,
            SKY-751) from a metric error.

        Raises:
            SdkItemError: When the run does not exist.
        """
        name = item.get("run")
        run = self._runs.get(name) if isinstance(name, str) else None
        if run is None:
            raise SdkItemError(f"There is no run {name!r}.")
        side_info: SideInfo = run["side_info"]
        if run["score"] is None:
            return {
                "error": str(side_info.get("error") or side_info.get(FEEDBACK_KEY) or METRIC_ERROR),
                "status": RUN_FAILED_STATUS if is_run_failed(side_info) else METRIC_ERROR,
            }
        answer: dict[str, Any] = {"score": self.server.raw_score(run["score"])}
        feedback = scorer_feedback_text(side_info)
        if feedback:
            answer["feedback"] = feedback
        if isinstance(side_info.get(SCORES_KEY), dict):
            answer["scores"] = side_info[SCORES_KEY]
        return answer

    def _history(self, item: dict[str, Any]) -> dict[str, Any]:
        """Read the run's events, as the openascent local runner does.

        Args:
            item: ``{"scope", "after", "limit", "steps"}``; each key is optional.

        Returns:
            ``{"events": [...], "next": <index>}``.

        Raises:
            SdkItemError: When a key has a value that is not valid.
        """
        scope, after, limit = item.get("scope", "run"), item.get("after", 0), item.get("limit", 100)
        steps = item.get("steps", list(HISTORY_STEPS))
        if scope not in ("run", "repository"):
            raise SdkItemError('scope must be "run" or "repository".')
        for name, value in (("after", after), ("limit", limit)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise SdkItemError(f"{name} must be an integer from 0.")
        if not isinstance(steps, list) or not set(steps) <= set(HISTORY_STEPS):
            raise SdkItemError(f"steps must be a list of {', '.join(HISTORY_STEPS)}.")
        chosen = [event for event in self.events if event["index"] >= after and event["step"] in steps][:limit]
        return {"events": chosen, "next": chosen[-1]["index"] + 1 if chosen else after}

    def _memory(self, item: dict[str, Any]) -> dict[str, Any]:
        """Read or write one program note of this run.

        Args:
            item: ``{"op": "get" | "set" | "delete" | "list", ...}``.

        Returns:
            The openascent memory result.

        Raises:
            SdkItemError: When the item is not valid or the value is too large.
        """
        op = item.get("op")
        if op not in MEMORY_OPS:
            raise SdkItemError(f"op must be one of {', '.join(MEMORY_OPS)}.")
        if op == "list":
            prefix = item.get("prefix", "")
            if not isinstance(prefix, str):
                raise SdkItemError("prefix must be a string.")
            return {"keys": sorted(key for key in self.notes if key.startswith(prefix))}
        key = item.get("key")
        if not isinstance(key, str) or not key:
            raise SdkItemError("key must be a non-empty string.")
        if op == "get":
            return {"found": key in self.notes, "value": self.notes.get(key)}
        if op == "set":
            if "value" not in item:
                raise SdkItemError("set needs a value.")
            size = len(json.dumps(item["value"]))
            if size > MAX_NOTE_BYTES:
                raise SdkItemError(f"A note may hold at most {MAX_NOTE_BYTES} bytes of JSON.")
            if sum(self._note_sizes.values()) - self._note_sizes.get(key, 0) + size > MAX_NOTES_BYTES:
                raise SdkItemError(f"The notes of a run may hold at most {MAX_NOTES_BYTES} bytes of JSON.")
            self.notes[key] = item["value"]
            self._note_sizes[key] = size
        else:
            self.notes.pop(key, None)
            self._note_sizes.pop(key, None)
        return {}

    def _log(self, item: dict[str, Any]) -> dict[str, Any]:
        """Write one log event to the run's log and its progress stream.

        Args:
            item: ``{"event": <name>, "fields": {...}}``.

        Returns:
            ``{}``.

        Raises:
            SdkItemError: When the item is not valid or its fields are too large.
        """
        event, fields = item.get("event"), item.get("fields", {})
        if not isinstance(event, str) or not event or not isinstance(fields, dict):
            raise SdkItemError("A log item is {'event': <name>, 'fields': {...}}.")
        if len(json.dumps(fields)) > MAX_NOTE_BYTES:
            raise SdkItemError(f"Log fields may hold at most {MAX_NOTE_BYTES} bytes of JSON.")
        logger.info("optimizer %s: %s", event, fields)
        if self.ctx.progress_callback is not None:
            self.ctx.progress_callback(PROGRESS_SDK_LOG, {"event": event, "fields": fields})
        return {}

    def completed_best(self) -> tuple[str, float, str] | None:
        """Return the best candidate that every case of a split scored, with no failed case.

        The eval server's best running mean mixes minibatch and full-split scores, so a stopped program's result is
        a candidate that a full split scored. The validation split ranks first, as it ranks the run's versions.

        Returns:
            The candidate id, its engine-scale mean and the split, or ``None`` when no candidate completed a split.
        """
        for split in ("val", "train"):
            best: tuple[str, float] | None = None
            for key, means in self._completed.items():
                mean = means.get(split)
                if mean is not None and (best is None or mean > best[1]):
                    best = (key, mean)
            if best is not None:
                return best[0], best[1], split
        return None

    def _scored(self, candidate: str, split: str, case: int, score: float | None) -> None:
        """Count one score, and announce the candidate once every case of a split has a score.

        Args:
            candidate: The candidate id.
            split: ``train`` or ``val``.
            case: The case index.
            score: The engine-scale score, or ``None`` after a metric error.
        """
        scores = self._scores.setdefault((candidate, split), {})
        scores[case] = score
        means = self._completed.setdefault(candidate, {})
        if split in means or len(scores) < max(1, len(self.task.cases if split == "train" else self.task.valset)):
            return
        known = [(index, value) for index, value in sorted(scores.items()) if value is not None]
        # A version with a metric error on any case has no score (SKY-350): its node shows none.
        crashed = len(known) < len(scores)
        means[split] = None if crashed else sum(value for _, value in known) / len(known)
        if candidate in self._announced:
            return
        # The tree links a version to its parent only when the parent is a node of the tree.
        parent = self._parents.get(candidate)
        generation = self._announced[parent] + 1 if parent in self._announced else 0
        self._announced[candidate] = generation
        number = self._numbers[candidate]
        # The display id of a case is its index in the train cases and then the validation cases.
        offset = 0 if split == "train" else len(self.task.cases)
        emit_candidate(
            self.ctx.progress_callback,
            candidate_id=str(number),
            parent_id=str(self._numbers[parent]) if parent in self._announced else None,
            generation=generation,
            score=means[split],
            per_example=[(str(offset + index), value) for index, value in known]
            if len(self.task.cases if split == "train" else self.task.valset) and not crashed
            else [],
            candidate=self.values[candidate],
            discovered_at_evals=self.server.used,
            # The baseline comes from no edit, so it pairs with no model call.
            iteration=None if candidate == self.baseline else number,
        )

    def _brief(self, parents: list[Candidate], instruction: str, context: Any) -> str:
        """Write the Proposer's brief: the goal, the path rules or the parent text, the instruction and the context.

        Args:
            parents: The parent values; the first is the one to change.
            instruction: The program's instruction.
            context: The program's context, such as feedback.

        Returns:
            The brief.
        """
        if self.repo:
            assert self.ctx.repo_seed is not None
            lines = ["Write one new version: change the files of this repository in place."]
        else:
            lines = ["Write one improved version of the candidate."]
        if self.task.objective:
            lines.append(f"## Objective\n{self.task.objective}")
        if self.task.background:
            lines.append(f"## Background\n{self.task.background}")
        if self.repo:
            assert self.ctx.repo_seed is not None
            lines.extend(_path_rules(self.ctx.repo_seed))
        else:
            lines.append(f"## Current candidate\n```\n{_as_text(parents[0])}\n```")
            for index, other in enumerate(parents[1:], start=2):
                lines.append(f"## Candidate {index}\n```\n{_as_text(other)}\n```")
        if instruction:
            lines.append(f"## Instruction\n{instruction}")
        if context not in (None, "", [], {}):
            lines.append(f"## Context\n{context if isinstance(context, str) else json.dumps(context, indent=1)}")
        if not self.repo:
            shape = "a JSON object with the same keys" if isinstance(parents[0], dict) else "the full new text"
            lines.append(f"Answer with {shape} inside one ``` block.")
        return "\n\n".join(lines)


class WorkerSdk:
    """Call a :class:`StepRunner` in the same process, with the call ids of the openascent SDK."""

    def __init__(self, runner: StepRunner) -> None:
        """Bind the SDK to its runner.

        Args:
            runner: The run's step runner.
        """
        self.runner = runner
        self.input = dict(runner.input)
        self._seq = 0
        self._last_id = ""

    def edit(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Ask the Proposer for one new candidate for each item.

        Args:
            items: The edit items.

        Returns:
            One result for each item.
        """
        return self._step("edit", items)

    def run(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Run a candidate on one case for each item.

        Args:
            items: The run items.

        Returns:
            One result for each item.
        """
        return self._step("run", items)

    def eval(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Score one run with the metric for each item.

        Args:
            items: The eval items.

        Returns:
            One result for each item.
        """
        return self._step("eval", items)

    def history(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Read events of edit, run and eval calls.

        Args:
            items: The history items.

        Returns:
            One result for each item.
        """
        return self._step("history", items)

    def memory(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Read and write the program's notes.

        Args:
            items: The memory items.

        Returns:
            One result for each item.
        """
        return self._step("memory", items)

    def log(self, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Send log events.

        Args:
            items: The log items.

        Returns:
            One result for each item.
        """
        return self._step("log", items)

    def _step(self, step: str, items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Make one step call with a stable call id.

        Args:
            step: The step name.
            items: The items.

        Returns:
            One result for each item.

        Raises:
            ValueError: When the items are not a list of objects.
        """
        if not isinstance(items, list | tuple) or not all(isinstance(item, dict) for item in items):
            raise ValueError(f"The {step} items must be a list of dicts.")
        listed = [dict(item) for item in items]
        if not listed:
            return []
        self._seq += 1
        self._last_id = call_id(self._seq, step, listed, self._last_id)
        return self.runner.handle(step, self._last_id, listed)


class ProgramEngine:
    """Run an optimizer program as one engine of the registry."""

    def __init__(
        self,
        name: str,
        program: Program,
        *,
        settings: Callable[[Task, EngineContext], Mapping[str, Any]] | None = None,
    ) -> None:
        """Bind the engine to its program.

        Args:
            name: The engine id, such as ``"best_of_n"``.
            program: The program's ``optimize(sdk)``.
            settings: Gives more input keys for the program from the run's task and context.
        """
        self.name = name
        self._program = program
        self._settings = settings

    def run(self, task: Task, server: EvalServer, ctx: EngineContext) -> Result:
        """Run the program, then return the version it names.

        Args:
            task: The starting point, goal and cases.
            server: The budgeted scorer.
            ctx: The run's Proposer, box calls and stop settings.

        Returns:
            The program's best version.

        Raises:
            ServiceError: When nothing was scored and the run has no seed.
            BudgetReached: When the spending budget stops the run; it carries the best version so far.
        """
        options = ctx.native_options
        if (
            options is not None
            and options.repo is not None
            and not (ctx.proposer is not None and ctx.repo_seed is not None)
        ):
            raise ServiceError(f"The {self.name} optimizer runs a repository only on the worker engine loop.")
        extra = self._settings(task, ctx) if self._settings is not None else None
        runner = StepRunner(task, server, ctx, input_extra=extra)
        try:
            output = self._program(WorkerSdk(runner))
        except BudgetExhaustedError:
            # The scorer budget is spent: the run's best version so far is the result.
            output = None
        except BudgetReached as stop:
            # The spending budget stopped the run; the service publishes the best version so far. A built-in program
            # can leave its own output, such as GEPA's front from its state file, in the stop's result.
            output = stop.result if isinstance(stop.result, dict) else None
            if stop.result is None or output is not None:
                stop.result = None
                named = output is not None and output.get("best") in runner.values
                if named or runner.completed_best() is not None:
                    stop.result = program_result(runner, output)
                    stop.evidence.update(
                        selection_scope=stop.result.metadata.get("selection_scope", "training"),
                        final_evaluation_completed=False,
                        final_evaluation_reason="budget_reached",
                    )
            raise
        result = program_result(runner, output)
        result.metadata.setdefault("engine", self.name)
        return result


def program_result(runner: StepRunner, output: Any) -> Result:
    """Build the run's result from the program's output and what the eval server scored.

    The output's ``best`` names the version; ``score`` is its metric score, such as a validation mean. With no
    ``best``, the result is the eval server's best version.

    Args:
        runner: The run's step runner.
        output: The program's return value, ``{"best": <id>, "score": <float>}``.

    Returns:
        The result.

    Raises:
        ServiceError: When nothing has a score and the run has no seed.
    """
    server = runner.server
    metadata: dict[str, Any] = {"sdk_calls": runner.journal.finished}
    if isinstance(output, dict) and isinstance(output.get("metadata"), dict):
        metadata.update(_engine_metadata(runner, output["metadata"]))
    best_id = output.get("best") if isinstance(output, dict) else None
    if isinstance(best_id, str) and best_id in runner.values:
        assert isinstance(output, dict)
        best = runner.values[best_id]
        score = output.get("score")
        if isinstance(score, int | float) and not isinstance(score, bool) and math.isfinite(score):
            best_score = server.raw_score(float(score))
            metadata["selection_scope"] = str(output.get("selection_scope", "training"))
        else:
            best_score = server.mean_score(best)
        return Result(best_candidate=best, best_score=best_score, total_evals=server.used, metadata=metadata)
    completed = runner.completed_best()
    if completed is not None:
        metadata["selection_scope"] = "validation" if completed[2] == "val" else "training"
        return Result(
            best_candidate=runner.values[completed[0]],
            best_score=completed[1],
            total_evals=server.used,
            metadata=metadata,
        )
    if runner.seedless:
        raise ServiceError("The optimizer stopped before producing a fully evaluated candidate.")
    return Result(
        best_candidate=runner.values[runner.baseline], best_score=None, total_evals=server.used, metadata=metadata
    )


def _engine_metadata(runner: StepRunner, extra: dict[str, Any]) -> dict[str, Any]:
    """Copy a built-in program's metadata into the result, with each candidate id of its tree as its value.

    A program gives scores in the metric's own scale; the result metadata keeps engine-scale scores, as the service
    turns them back (``_raw_engine_scores``).

    Args:
        runner: The run's step runner.
        extra: The program's ``metadata``; its ``candidate_tree`` nodes name candidates by id.

    Returns:
        The metadata for the result.
    """
    metadata = dict(extra)
    nodes = metadata.pop("candidate_tree", None)
    if isinstance(nodes, list):
        metadata["candidate_tree"] = [
            {
                **node,
                "candidate": runner.values[node["candidate"]],
                "val_score": runner.server.raw_score(node.get("val_score")),
            }
            for node in nodes
            if isinstance(node, dict) and node.get("candidate") in runner.values
        ]
    return metadata


def _parse_reply(reply: str, parent: Candidate) -> Candidate:
    """Take the new candidate out of a text Proposer's reply.

    Args:
        reply: The model's reply.
        parent: The parent value; its type decides the shape.

    Returns:
        The text in the reply's last ``` block (the whole reply when it has none), or the parts of a JSON object.

    Raises:
        SdkItemError: When the reply has no text, or a parts reply is not a JSON object of text values with the
            parent's keys.
    """
    blocks = _FENCE.findall(reply)
    text = (blocks[-1] if blocks else reply).strip("\n")
    if not isinstance(parent, dict):
        if not text.strip():
            raise SdkItemError("The Proposer gave no text.")
        return text
    try:
        parts = json.loads(text)
    except ValueError as error:
        raise SdkItemError(f"The Proposer's reply is not JSON: {error}") from error
    if not isinstance(parts, dict) or set(parts) != set(parent) or not all(isinstance(v, str) for v in parts.values()):
        raise SdkItemError("The Proposer's reply must have the same keys as the candidate, each with text.")
    return parts


def _as_text(value: Candidate) -> str:
    """Show a candidate value as text.

    Args:
        value: The text or parts.

    Returns:
        The text, or the parts as JSON.
    """
    return value if isinstance(value, str) else json.dumps(value, indent=1, sort_keys=True)


def _path_rules(seed: RepoSeed) -> list[str]:
    """Write the repository's path rules for the Proposer, without a hidden path.

    The engine never learns a hidden name (E61), so the rules leave out each hidden path and each path inside a
    hidden folder.

    Args:
        seed: The run's repository seed and path rules.

    Returns:
        The rule lines.
    """
    editable = [path for path in map(posixpath.normpath, seed.editable_paths) if _visible(seed, path)]
    fixed = [path for path in map(posixpath.normpath, seed.readonly_paths) if _visible(seed, path)]
    # A constrained path may change, but only within the rules of the repository's constraints file.
    constrained = sorted({path for path in map(posixpath.normpath, seed.constrained_paths) if _visible(seed, path)})
    labels = ["the whole repository" if path == "." else f"`{path}`" for path in editable]
    lines = [f"You may change: {_path_list(labels) or 'nothing'}."]
    if fixed:
        lines.append("Do not change: " + _path_list([f"`{path}`" for path in fixed]) + ".")
    if constrained:
        lines.append(
            "You may change these paths only within the rules of the constraints file: "
            + _path_list([f"`{path}`" for path in constrained])
            + "."
        )
    return lines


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
        ``True`` when the brief may name the path.
    """
    return hashed_kind(seed.hidden_hashes, path) is None


def _path_problem(seed: RepoSeed, path: str) -> str | None:
    """Explain how changing ``path`` breaks the run's path rules.

    Args:
        seed: The run's repository seed and path rules.
        path: A repository-relative path that a Proposer step added, changed or removed.

    Returns:
        The reason, or ``None`` when the path is editable.
    """
    parts = path.split("/")
    # A case-insensitive file system writes ``.GIT/config`` into the ``.git`` folder.
    if path.startswith("/") or any(part in ("", ".", "..") or part.casefold() == ".git" for part in parts):
        return f"'{path}' is not a path inside the repository."
    # This check comes before the hidden check, so a hidden path outside the editable paths gets the same answer as
    # any other path there, and the answer does not show that it is hidden (SKY-353).
    if not inside(path, seed.editable_paths):
        return f"'{path}' is outside the editable paths."
    folded, exploits = path.casefold(), EXPLOITS_DIR.casefold()
    # A file at a parent of the exploits folder, such as ``.optimize``, would block the hidden suite too.
    if not _visible(seed, path) or inside(folded, [exploits]) or exploits.startswith(folded + "/"):
        # Generic text: the Proposer must not learn where the hidden files live (SKY-353).
        return f"'{path}' may not be changed."
    if any(root.startswith(path + "/") for root in (*seed.constrained_paths, *seed.readonly_paths)):
        # A file at a parent of a protected or read-only path replaces that path.
        return f"'{path}' may not be changed."
    if inside(path, seed.constrained_paths):
        return f"'{path}' is protected by the repository rules ([paths] protected)."
    if inside(path, seed.readonly_paths):
        return f"'{path}' is a submodule or Git LFS file, which are read-only."
    return None


def _start_tree(task: Task, ctx: EngineContext) -> str:
    """Return the repository baseline: the task's seed, else the run's seed tree.

    The seed is a tree of the run, or a patch against the run's seed tree. A continuous run gives the last run's best
    candidate, and a user can give a patch.

    Args:
        task: The task, with its seed.
        ctx: The engine context, with the run's seed tree and its tree calls.

    Returns:
        The baseline tree id.

    Raises:
        ServiceError: When the task's seed is not empty and is neither a tree that the run can see nor a patch that
            applies to the run's seed tree.
    """
    assert ctx.repo_seed is not None
    seed = task.seed_candidate
    if seed is None or seed == "":
        return ctx.repo_seed.tree_id
    # A silent fallback would start from the run's seed in place of the version that the caller gave.
    if not isinstance(seed, str):
        raise ServiceError("The seed is not a version of this run.")
    # Only a tree id goes to the tree calls; any other text is a patch.
    if not OBJECT_ID.fullmatch(seed):
        return _patched_seed(ctx, ctx.repo_seed.tree_id, seed)
    try:
        if ctx.list_files is not None and ctx.list_files(seed, "") is not None:
            return seed
    except (KeyError, IndexError):
        # These are bugs, not an unknown tree.
        raise
    except LookupError:
        pass
    raise ServiceError("The seed is not a version of this run.")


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
        ServiceError: When the seed is not a patch, the loop has no box calls, the patch does not apply, or it
            changes a path that the path rules protect.
    """
    patch = with_git_headers(seed)
    try:
        paths = patch_paths(patch)
    except ValueError:
        paths = []
    if not paths or ctx.put_files is None or ctx.run_command is None:
        raise ServiceError("The seed is not a version of this run.")
    tree = ctx.put_files({_SEED_PATCH: patch.encode("utf-8")}, base)
    command = f"{GIT} apply --binary --whitespace=nowarn {_SEED_PATCH}; status=$?; rm -f {_SEED_PATCH}; exit $status"
    try:
        result, applied = ctx.run_command(tree, command, ())
    except (TreeRejectedError, BoxFailureError) as error:
        raise ServiceError(f"The seed patch could not be applied: {error}") from error
    if result.timed_out or result.exit_code != 0:
        raise ServiceError("The seed patch does not apply to the repository.")
    if ctx.tree_entries is not None:
        refusal = _rule_refusal(ctx, _source_entries(ctx, base), _source_entries(ctx, applied))
        if refusal is not None:
            logger.warning("The seed patch breaks the path rules: %s", refusal)
            raise ServiceError("The seed patch changes a path that this run may not change.")
    return applied


def _model_cost(ctx: EngineContext) -> float:
    """Return the USD cost that the run's text model has used so far.

    Args:
        ctx: The engine context, with its reflection model.

    Returns:
        The model's ``total_cost``, or 0 when it keeps no cost.
    """
    cost = getattr(ctx.reflection_lm, "total_cost", 0.0)
    return float(cost) if isinstance(cost, int | float) else 0.0


def _source_entries(ctx: EngineContext, tree: str) -> dict[str, tuple[str, str]]:
    """Return the ``(mode, object_id)`` entries of a tree, without Python bytecode.

    Running the entry module writes bytecode in a ``__pycache__`` folder, and the scored patch leaves it out.

    Args:
        ctx: The engine context, with its tree entry call.
        tree: The tree id.

    Returns:
        The entries by path.
    """
    assert ctx.tree_entries is not None
    return {path: entry for path, entry in ctx.tree_entries(tree).items() if not is_bytecode_cache(path)}


def _rule_refusal(
    ctx: EngineContext, before: Mapping[str, tuple[str, str]], after: Mapping[str, tuple[str, str]]
) -> str | None:
    """Explain how a change of a repository tree broke the run's path rules.

    File ids alone miss a new symlink, a gitlink, an empty folder and a mode-only change, so this compares the full
    ``(mode, object_id)`` entries. Hidden paths never appear, because ``tree_entries`` leaves them out.

    Args:
        ctx: The engine context, with the run's path rules.
        before: The entries of the tree the change started from.
        after: The entries of the tree the change left.

    Returns:
        The reason, or ``None`` when every changed entry keeps the rules.
    """
    assert ctx.repo_seed is not None
    seed = ctx.repo_seed
    refusal = step_entry_refusal(before, after, lambda path: _path_problem(seed, path) is None)
    if refusal is None:
        return None
    changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
    return " ".join([refusal, *(problem for path in changed if (problem := _path_problem(seed, path)))])
