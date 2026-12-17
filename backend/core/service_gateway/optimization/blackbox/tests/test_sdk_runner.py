"""Tests for the in-worker optimizer SDK runner (SKY-1295).

Toy programs use a fake model and a fake scorer. No test uses the network or makes a paid call.
"""

from __future__ import annotations

from typing import Any

import pytest
from openascent.optimize import call_id

from core.exceptions import ServiceError

from ..protocol import BudgetExhaustedError, EngineContext, EvalServer, Task
from ..sdk_runner import PROGRESS_SDK_LOG, OptimizerSdk, ProgramEngine, StepRunner, WorkerSdk, candidate_id


def _server(max_evals: int = 20, direction: str = "maximize") -> EvalServer:
    """Return a server that scores a text version by its length, plus the case.

    Args:
        max_evals: The scorer-run cap.
        direction: ``maximize`` or ``minimize``.

    Returns:
        The server.
    """

    def score(candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Score by length; ``bad`` is a metric error.

        Args:
            candidate: The text.
            case: The case number, or ``None``.

        Returns:
            The score and the side information.
        """
        if candidate == "bad":
            return None, {"status": "metric_error", "error": "boom"}
        return float(len(str(candidate)) + (case or 0)), {"feedback": f"len {len(str(candidate))}"}

    return EvalServer(score, max_evals=max_evals, direction=direction)


def _context(replies: list[str], events: list[tuple[str, dict[str, Any]]] | None = None) -> EngineContext:
    """Return a context whose model gives ``replies`` in order.

    Args:
        replies: The model's replies.
        events: Keeps each progress event, when given.

    Returns:
        The context.
    """
    prompts: list[Any] = []

    def model(prompt: Any) -> str:
        """Give the next reply.

        Args:
            prompt: The model's prompt.

        Returns:
            The next reply.
        """
        prompts.append(prompt)
        return replies[len(prompts) - 1]

    def sink(kind: str, data: dict[str, Any]) -> None:
        """Keep each progress event.

        Args:
            kind: The event kind.
            data: The event data.
        """
        if events is not None:
            events.append((kind, data))

    return EngineContext(reflection_lm=model, run_dir="/tmp", progress_callback=sink)


def _climb(sdk: OptimizerSdk) -> dict[str, Any]:
    """Edit twice from the baseline, run and score each version on every case, and name the best."""
    parent = sdk.input["baseline"]
    totals: dict[str, float] = {}
    for _ in range(2):
        (made,) = sdk.edit([{"parents": [parent], "instruction": "make it longer"}])
        candidate = made["candidate"]
        runs = sdk.run([{"candidate": candidate, "case": case} for case in range(sdk.input["cases"])])
        scores = sdk.eval([{"run": run["run"]} for run in runs])
        totals[candidate] = sum(score["score"] for score in scores)
        parent = candidate
    sdk.log([{"event": "done", "fields": {"versions": 2}}])
    return {"best": max(totals, key=lambda key: totals[key])}


def test_program_engine_returns_the_version_the_program_names() -> None:
    """Run a program as an engine and return the version that its output names."""
    events: list[tuple[str, dict[str, Any]]] = []
    engine = ProgramEngine("toy", _climb)
    result = engine.run(Task(seed_candidate="a", cases=[0, 1]), _server(), _context(["```\nabc\n```", "ab"], events))
    assert result.best_candidate == "abc"
    assert result.best_score == 3.5
    assert result.total_evals == 4
    assert (PROGRESS_SDK_LOG, {"event": "done", "fields": {"versions": 2}}) in events
    announced = [data for kind, data in events if kind == "candidate"]
    # The baseline is number 0; it was never scored, so each version is a root of the tree.
    assert [event["candidate_id"] for event in announced] == ["1", "2"]
    assert announced[0]["parent_id"] is None


def test_input_names_the_baseline_and_the_cases() -> None:
    """Give the program the baseline id, the case counts, the budget and the direction."""
    runner = StepRunner(Task(seed_candidate="a", cases=[0, 1], valset=[5]), _server(direction="minimize"), _context([]))
    assert runner.input["baseline"] == candidate_id("a")
    assert (runner.input["cases"], runner.input["val_cases"]) == (2, 1)
    assert runner.input["budget"] == {"evals": 20, "planned": 20}
    assert runner.input["direction"] == "minimize"


def test_eval_gives_the_metric_score_of_a_minimize_run() -> None:
    """Give the metric's own score, also for a minimize run."""
    runner = StepRunner(Task(seed_candidate="abcd", cases=[0]), _server(direction="minimize"), _context([]))
    sdk = WorkerSdk(runner)
    (run,) = sdk.run([{"candidate": runner.baseline, "case": 0}])
    (score,) = sdk.eval([{"run": run["run"]}])
    assert score == {"score": 4.0, "feedback": "len 4"}


def test_item_failures_become_error_results() -> None:
    """Give one error result for each bad item, and answer the good items."""
    runner = StepRunner(Task(seed_candidate="a", cases=[0]), _server(), _context([]))
    sdk = WorkerSdk(runner)
    results = sdk.run(
        [
            {"candidate": runner.baseline, "case": 0},
            {"candidate": "nope", "case": 0},
            {"candidate": runner.baseline, "case": 3},
            {"candidate": runner.baseline},
            {"candidate": runner.baseline, "case": 0, "split": "test"},
        ]
    )
    assert "run" in results[0]
    assert all(set(result) == {"error"} for result in results[1:])
    assert sdk.eval([{"run": "r99"}]) == [{"error": "There is no run 'r99'."}]
    assert "error" in sdk.edit([{"parents": []}])[0]


def test_metric_error_is_an_eval_error() -> None:
    """Give a run whose metric failed an error result in eval."""
    runner = StepRunner(Task(seed_candidate="bad", cases=[0]), _server(), _context([]))
    sdk = WorkerSdk(runner)
    (run,) = sdk.run([{"candidate": runner.baseline, "case": 0}])
    assert sdk.eval([{"run": run["run"]}]) == [{"error": "boom", "status": "metric_error"}]


def test_finished_call_id_is_not_run_again() -> None:
    """Answer a repeated call id from the journal, with no new scorer call."""
    server = _server()
    runner = StepRunner(Task(seed_candidate="a", cases=[0]), server, _context([]))
    items = [{"candidate": runner.baseline, "case": 0}]
    key = call_id(1, "run", items)
    first = runner.handle("run", key, items)
    again = runner.handle("run", key, items)
    assert first == again
    assert server.used == 1


def test_worker_sdk_uses_the_openascent_call_ids() -> None:
    """Make the same call ids as the openascent SDK, so a program gets the same ids in or out of the worker."""
    runner = StepRunner(Task(seed_candidate="a", cases=[0]), _server(), _context([]))
    sdk = WorkerSdk(runner)
    sdk.run([{"candidate": runner.baseline, "case": 0}])
    sdk.log([{"event": "x", "fields": {}}])
    first = call_id(1, "run", [{"candidate": runner.baseline, "case": 0}])
    assert [event["call_id"] for event in runner.events] == [first]
    assert runner.journal.finished == 2


def test_history_reads_the_run_events() -> None:
    """Read edit, run and eval events with paging."""
    runner = StepRunner(Task(seed_candidate="a", cases=[0]), _server(), _context(["bb"]))
    sdk = WorkerSdk(runner)
    (made,) = sdk.edit([{"parents": [runner.baseline]}])
    (run,) = sdk.run([{"candidate": made["candidate"], "case": 0}])
    sdk.eval([{"run": run["run"]}])
    (page,) = sdk.history([{"limit": 2}])
    assert [event["step"] for event in page["events"]] == ["edit", "run"]
    (rest,) = sdk.history([{"after": page["next"]}])
    assert [event["step"] for event in rest["events"]] == ["eval"]
    assert "error" in sdk.history([{"scope": "everything"}])[0]


def test_memory_keeps_notes_in_order() -> None:
    """Apply memory items in order, and refuse a note that is too large."""
    runner = StepRunner(Task(seed_candidate="a"), _server(), _context([]))
    sdk = WorkerSdk(runner)
    results = sdk.memory(
        [
            {"op": "get", "key": "plan"},
            {"op": "set", "key": "plan", "value": ["shorter"]},
            {"op": "get", "key": "plan"},
            {"op": "list", "prefix": "p"},
            {"op": "delete", "key": "plan"},
            {"op": "set", "key": "big", "value": "x" * 70_000},
        ]
    )
    assert results[:5] == [
        {"found": False, "value": None},
        {},
        {"found": True, "value": ["shorter"]},
        {"keys": ["plan"]},
        {},
    ]
    assert "error" in results[5]


def test_parts_candidates_round_trip_as_json() -> None:
    """Let the Proposer change a named-parts candidate through a JSON reply."""
    runner = StepRunner(
        Task(seed_candidate={"a": "x", "b": "y"}), _server(), _context(['```json\n{"a": "x2", "b": "y"}\n```', "{}"])
    )
    sdk = WorkerSdk(runner)
    (made,) = sdk.edit([{"parents": [runner.baseline]}])
    assert runner.values[made["candidate"]] == {"a": "x2", "b": "y"}
    assert "error" in sdk.edit([{"parents": [runner.baseline], "instruction": "again"}])[0]


def test_budget_stop_leaves_the_program() -> None:
    """Pass the budget stop through to the caller; it is no item error."""
    runner = StepRunner(Task(seed_candidate="a", cases=[0]), _server(max_evals=1), _context([]))
    sdk = WorkerSdk(runner)
    sdk.run([{"candidate": runner.baseline, "case": 0}])
    with pytest.raises(BudgetExhaustedError):
        sdk.run([{"candidate": runner.baseline, "case": 0}])


def test_unscored_run_keeps_the_seed() -> None:
    """Return the seed with no score when the program scores nothing."""
    result = ProgramEngine("idle", lambda sdk: None).run(Task(seed_candidate="a"), _server(), _context([]))
    assert (result.best_candidate, result.best_score) == ("a", None)


def test_unscored_seedless_run_fails() -> None:
    """Fail a run with no seed and no scored version."""
    with pytest.raises(ServiceError):
        ProgramEngine("idle", lambda sdk: None).run(Task(seed_candidate=None), _server(), _context([]))


def test_output_score_sets_the_selection_scope() -> None:
    """Take the output's score as the result's score, such as a validation mean."""

    def pick(sdk: OptimizerSdk) -> dict[str, Any]:
        """Run the baseline once and name it with a validation score."""
        sdk.run([{"candidate": sdk.input["baseline"], "case": 0}])
        return {"best": sdk.input["baseline"], "score": 9.0, "selection_scope": "validation"}

    result = ProgramEngine("pick", pick).run(
        Task(seed_candidate="a", cases=[0]), _server(direction="minimize"), _context([])
    )
    assert result.best_score == -9.0
    assert result.metadata["selection_scope"] == "validation"
