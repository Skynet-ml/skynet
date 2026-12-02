"""Exercise the AutoResearch prompts, evidence and stop rules, and the shared engine helpers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gepa.oa.budget import BudgetTracker
from gepa.oa.config import OptimizeAnythingConfig
from gepa.oa.eval_server import EvalServer
from gepa.oa.task import Task

from core.service_gateway.optimization.blackbox import native_engines


def _config(engine: str, **engine_config: Any) -> OptimizeAnythingConfig:
    """Build the run config the sandbox runner would build.

    Args:
        engine: Engine id.
        **engine_config: Engine knobs beyond the model.

    Returns:
        A config with a temporary run directory left for the caller to set.
    """
    return OptimizeAnythingConfig(engine=engine, max_evals=10, engine_config={"model": "claude-test", **engine_config})


def test_adapt_fails_loudly_on_drifted_or_ambiguous_snippets() -> None:
    """Every substitution must match exactly once so a pin bump cannot silently change meaning."""
    assert native_engines.adapt("one two three", [("two", "2"), ("one", "three", "all")]) == "all"
    with pytest.raises(RuntimeError, match="matched 0 times"):
        native_engines.adapt("one two", [("three", "3")])
    with pytest.raises(RuntimeError, match="matched 2 times"):
        native_engines.adapt("two two", [("two", "2")])
    with pytest.raises(RuntimeError, match="inverted"):
        native_engines.adapt("one two", [("two", "one", "x")])


def test_the_autoresearch_brief_names_the_eval_script_and_the_budget_marker() -> None:
    """The AutoResearch brief tells the agent how to score a file and how a budget stop looks."""
    brief = native_engines.AutoResearchEngine(_config("autoresearch"))
    brief.example_ids = ["a"]
    text = brief._brief()
    assert "./eval.sh <file> <example_id>" in text
    assert "BUDGET_EXHAUSTED" in text


def test_autoresearch_directives_follow_the_evidence(tmp_path: Path) -> None:
    """Complementary frontier members trigger a combine round; stalls trigger a pivot.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    engine = native_engines.AutoResearchEngine(_config("autoresearch"))
    engine.work_dir = tmp_path
    (tmp_path / "archive").mkdir()
    engine.round = 1
    assert engine._directive(0, False) == "survey"
    specialist = native_engines.Observation("x", 0.5, {"a": 1.0, "b": 0.0}, {}, True, 1)
    generalist = native_engines.Observation("y", 0.625, {"a": 0.5, "b": 0.75}, {}, True, 1)
    for observation in (specialist, generalist):
        engine._observe(observation)
    assert native_engines.pareto_front(engine._table(), engine._ranking()) == ["y", "x"]
    assert engine._partner() == ("x", ["a"])
    engine.round, engine.directives = 2, ["survey"]
    assert engine._directive(0, True) == "combine"
    engine.directives.append("combine")
    assert engine._directive(0, True) == "exploit"
    assert engine._directive(1, False) == "explore"
    assert engine._directive(2, False) == "pivot"
    table = engine._table()
    assert "`c001` beats the leader `c002` on `a`" in engine._directive_text("combine", table, ["y", "x"])


def test_autoresearch_checkpoints_every_single_task_answer(tmp_path: Path) -> None:
    """Without cases each scored version becomes a checkpoint, so the run view can chart it.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    task = Task(name="single", seed_candidate="seed", objective="be better")
    single = EvalServer(
        task, lambda candidate, example=None: (len(candidate) / 10, {"feedback": "ok"}), BudgetTracker(max_evals=5)
    )
    config = _config("autoresearch")
    config.run_dir = str(tmp_path / "run")
    engine = native_engines.AutoResearchEngine(config)
    engine.example_ids = []
    single.start()
    try:
        engine._layout(task, single)
        restore = engine._record(single)
        single.evaluate("seed")
        single.evaluate("better")
        restore()
    finally:
        single.stop()
    ids = single._candidate_registry
    assert [(e["candidate_id"], e["val_score"]) for e in single.progress_log] == [
        (ids["seed"], 0.4),
        (ids["better"], 0.6),
    ]


def test_named_scores_become_pareto_columns_without_cases() -> None:
    """Without cases, named scores are the per-example table's columns, so the front and combine still work.

    A named score without feedback (SKY-769) still is a column, with an empty note.
    """
    named_a = {"scores": {"accuracy": {"score": 1.0, "feedback": "all right"}, "style": {"score": 0.0}}}
    named_b = {"scores": {"accuracy": {"score": 0.5, "feedback": "half"}, "style": {"score": 1.0, "feedback": "nice"}}}

    columns_a, notes_a = native_engines.named_score_columns([named_a])
    columns_b, _ = native_engines.named_score_columns([named_b])

    assert columns_a == {"score:accuracy": 1.0, "score:style": 0.0}
    assert notes_a == {"score:accuracy": "all right", "score:style": ""}
    assert columns_b == {"score:accuracy": 0.5, "score:style": 1.0}
    table = {"a": columns_a, "b": columns_b}
    assert native_engines.pareto_front(table, {"a": 0.5, "b": 0.75}) == ["b", "a"]


def test_a_missing_column_never_beats_a_negative_engine_score() -> None:
    """A minimize run gives negative engine scores; a missing column must not count as 0.0 and win (SKY-750)."""
    table = {"a": {"e1": -0.5, "e2": -0.5}, "b": {"e1": -0.4}}

    assert native_engines.pareto_front(table, {"a": -0.5, "b": -0.4}) == ["b", "a"]


def test_a_missing_score_shows_as_n_a_in_the_agent_report() -> None:
    """The report writes ``n/a`` for a missing column, not ``-inf`` (SKY-750)."""
    assert native_engines._shown(native_engines._MISSING_SCORE) == "n/a"
    assert native_engines._shown(-0.5) == "-0.500"


def test_the_task_brief_says_scores_are_on_the_engine_scale() -> None:
    """The agent learns that higher is always better and that a score may be negative (SKY-750)."""
    task = Task(name="t", seed_candidate="seed", objective="be better")

    for example_ids in ([], ["e1"]):
        assert "higher is always better, and a score may be negative" in native_engines.task_brief(task, example_ids)


def test_named_scores_average_over_cases_with_their_feedback() -> None:
    """With cases, each named score's column is its mean, and every case's note is kept."""
    infos = [
        {"scores": {"accuracy": {"score": 1.0, "feedback": "case one fine"}}},
        {"scores": {"accuracy": {"score": 0.0, "feedback": "case two wrong"}}},
    ]

    columns, notes = native_engines.named_score_columns(infos)

    assert columns == {"score:accuracy": 0.5}
    assert "case one fine" in notes["score:accuracy"]
    assert "case two wrong" in notes["score:accuracy"]


def test_repo_gepa_reflection_shows_each_named_score_with_its_feedback() -> None:
    """GEPA gets numeric named scores for its frontier; the repo proposer still reads each one's feedback."""
    shaped = native_engines.gepa_named_scores(
        {"feedback": "overall ok", "scores": {"tests": {"score": 0.5, "feedback": "two failing"}}}
    )
    assert shaped["scores"] == {"tests": 0.5}
    record = {
        "feedback": shaped["feedback"],
        "Scores (Higher is Better)": shaped["scores"],
        "Feedback per score": shaped["Feedback per score"],
    }

    text = native_engines.record_text(record)

    assert "overall ok" in text
    assert "tests: 0.5" in text
    assert "two failing" in text


def test_the_brief_and_columns_say_lower_is_better_for_a_minimize_named_score() -> None:
    """The agent reads that a lower-is-better column holds the negated value (SKY-775)."""
    columns, notes = native_engines.named_score_columns(
        [{"scores": {"cost_usd": {"score": 0.05, "feedback": "", "direction": "minimize"}}}]
    )

    assert columns == {"score:cost_usd": -0.05}
    assert notes["score:cost_usd"].startswith("Lower is better")
    assert "holds its negated value" in native_engines.task_brief(Task(name="t", seed_candidate="s"), [])


def test_gepa_reflection_shows_a_minimize_named_score_raw_with_its_direction() -> None:
    """GEPA's frontier holds the negated cost; the proposer text shows the raw cost and says lower is better."""
    record = {
        "Scores (Higher is Better)": {"cost_usd": -0.06, "recall": 0.8},
        "Lower is better": ["cost_usd"],
    }

    text = native_engines.record_text(record)

    assert "cost_usd: 0.06 (lower is better)" in text
    assert "recall: 0.8" in text
    assert "recall: 0.8 (" not in text


def test_a_budget_stop_is_not_a_cli_failure() -> None:
    """Sessions the engine stopped or that ran out of budget end the run normally."""
    for outcome in (
        native_engines.ProposerOutcome("s", 0.0, True, "", budget_exhausted=True, killed=False, returncode=1),
        native_engines.ProposerOutcome("s", 0.0, True, "", budget_exhausted=False, killed=True, returncode=-15),
        native_engines.ProposerOutcome("s", 0.0, False, "done", budget_exhausted=False, killed=False, returncode=0),
    ):
        outcome.raise_if_failed("round1")


def test_the_state_table_marks_a_minimize_named_column_as_negated(tmp_path: Path) -> None:
    """``STATE.md`` names each minimize named column, so the agent reads its negated value right (SKY-775).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    config = _config("autoresearch")
    config.run_dir = str(tmp_path)
    engine = native_engines.AutoResearchEngine(config)
    engine.example_ids = ["e1"]
    for folder in ("frontier", "archive"):
        (engine.work_dir / folder).mkdir(parents=True)
    side_info = {"scores": {"cost_usd": {"score": 0.06, "feedback": "", "direction": "minimize"}, "recall": 0.8}}
    named, named_feedback = native_engines.named_score_columns([side_info])
    engine._observe(native_engines.Observation("v1", 0.5, {"e1": 0.5, **named}, {"e1": "", **named_feedback}, True, 1))

    engine._write_state(SimpleNamespace(budget=SimpleNamespace(remaining=6)), "survey")

    state = (engine.work_dir / "STATE.md").read_text(encoding="utf-8")
    assert "| `score:cost_usd` (lower is better, negated) | -0.06" in state
    assert "| `score:recall` | 0.8" in state
    assert "`score:recall` (lower" not in state
