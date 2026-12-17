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

from ....exceptions import ServiceError
from ....models.blackbox import UNCAPPED_PLAN_RUNS
from ....sandbox.trees import BoxFailureError, TreeRejectedError
from ....storage.step_log_store import OBJECT_ID
from ..budget_stop import BudgetReached
from .feedback import FEEDBACK_KEY, SCORES_KEY, emit_candidate, scorer_feedback_text
from .harness_bridge import hashed_kind
from .protocol import (
    BudgetExhaustedError,
    Candidate,
    EngineContext,
    EvalServer,
    RepoSeed,
    Result,
    SideInfo,
    Task,
    candidate_key,
)
from .repo_tree import patch_paths, with_git_headers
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
        self._generation: dict[str, int] = {}
        self._runs: dict[str, dict[str, Any]] = {}
        self._train_scores: dict[str, dict[int, float | None]] = {}
        self._announced: set[str] = set()
        self._edits = 0
        self.events: list[dict[str, Any]] = []
        self.notes: dict[str, Any] = {}
        self.repo = ctx.proposer is not None and ctx.repo_seed is not None
        baseline = _start_tree(task, ctx) if self.repo else task.seed_candidate
        self.baseline = None if baseline is None else self._register(baseline, None)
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
            self._generation[key] = 0 if parent is None else self._generation.get(parent, 0) + 1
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
        self._edits += 1
        brief = self._brief(values, instruction, item.get("context"))
        if self.repo:
            session = item.get("session")
            made: Candidate = self.ctx.propose(brief, str(values[0]), session=None if session is None else str(session))
        else:
            made = _parse_reply(self.ctx.reflection_lm(brief), values[0])
        key = self._register(made, parents[0])
        unchanged = key == parents[0]
        return {"candidate": key, "summary": "unchanged" if unchanged else "new version", "unchanged": unchanged}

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
        score, side_info = self.server.evaluate(value, None if case is None else cases[case])
        key = f"r{len(self._runs) + 1}"
        self._runs[key] = {"score": score, "side_info": side_info}
        if split == "train":
            self._train_scored(str(candidate), 0 if case is None else case, score)
        return {"run": key, "output": scorer_feedback_text(side_info), "elapsed_s": 0.0}

    def _eval(self, item: dict[str, Any]) -> dict[str, Any]:
        """Give the metric's answer for one run.

        Args:
            item: ``{"run": <id>}``.

        Returns:
            ``{"score", "feedback", "scores"}`` with the metric's own score.

        Raises:
            SdkItemError: When the run does not exist or its metric failed.
        """
        name = item.get("run")
        run = self._runs.get(name) if isinstance(name, str) else None
        if run is None:
            raise SdkItemError(f"There is no run {name!r}.")
        side_info: SideInfo = run["side_info"]
        if run["score"] is None:
            raise SdkItemError(str(side_info.get("error") or side_info.get(FEEDBACK_KEY) or "metric_error"))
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
            if len(json.dumps(item["value"])) > MAX_NOTE_BYTES:
                raise SdkItemError(f"A note may hold at most {MAX_NOTE_BYTES} bytes of JSON.")
            self.notes[key] = item["value"]
        else:
            self.notes.pop(key, None)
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

    def _train_scored(self, candidate: str, case: int, score: float | None) -> None:
        """Count one train score, and announce the candidate once every train case has a score.

        Args:
            candidate: The candidate id.
            case: The case index.
            score: The engine-scale score, or ``None`` after a metric error.
        """
        scores = self._train_scores.setdefault(candidate, {})
        scores[case] = score
        if candidate in self._announced or len(scores) < max(1, len(self.task.cases)):
            return
        self._announced.add(candidate)
        # A version with a metric error on any case has no score (SKY-350), and the event carries a number.
        known = [(index, value) for index, value in sorted(scores.items()) if value is not None]
        if len(known) < len(scores):
            return
        emit_candidate(
            self.ctx.progress_callback,
            candidate_id=candidate,
            parent_id=self._parents.get(candidate),
            generation=self._generation.get(candidate, 0),
            score=sum(value for _, value in known) / len(known),
            per_example=[(str(index), value) for index, value in known] if self.task.cases else [],
            candidate=self.values[candidate],
            discovered_at_evals=self.server.used,
            iteration=self._edits,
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
        extra = self._settings(task, ctx) if self._settings is not None else None
        runner = StepRunner(task, server, ctx, input_extra=extra)
        try:
            output = self._program(WorkerSdk(runner))
        except BudgetExhaustedError:
            # The scorer budget is spent: the run's best version so far is the result.
            output = None
        except BudgetReached as stop:
            # The spending budget stopped the run; the service publishes the best version so far.
            if stop.result is None and server.best_candidate is not None:
                stop.result = program_result(runner, None)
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
    if server.best_candidate is not None:
        return Result(
            best_candidate=server.best_candidate,
            best_score=server.best_score,
            total_evals=server.used,
            metadata=metadata,
        )
    if runner.baseline is None:
        raise ServiceError("The optimizer stopped before it scored any version.")
    return Result(
        best_candidate=runner.values[runner.baseline], best_score=None, total_evals=server.used, metadata=metadata
    )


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
        ServiceError: When the seed is not a patch, the loop has no box calls, or the patch does not apply.
    """
    patch = with_git_headers(seed)
    try:
        paths = patch_paths(patch)
    except ValueError:
        paths = []
    if not paths or ctx.put_files is None or ctx.run_command is None:
        raise ServiceError("The seed is not a version of this run.")
    tree = ctx.put_files({_SEED_PATCH: patch.encode("utf-8")}, base)
    command = f"git apply --binary --whitespace=nowarn {_SEED_PATCH}; status=$?; rm -f {_SEED_PATCH}; exit $status"
    try:
        result, applied = ctx.run_command(tree, command, ())
    except (TreeRejectedError, BoxFailureError) as error:
        raise ServiceError(f"The seed patch could not be applied: {error}") from error
    if result.timed_out or result.exit_code != 0:
        raise ServiceError("The seed patch does not apply to the repository.")
    return applied
