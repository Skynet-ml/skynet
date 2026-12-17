"""Tests for the built-in optimizer programs on the SDK, with a fake model and a fake scorer (SKY-1295).

No test uses the network or makes a paid call.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from ..programs import best_of_n, gepa
from ..protocol import EngineContext, EvalServer, Task
from ..sdk_runner import ProgramEngine


def _server(max_evals: int, direction: str = "maximize") -> EvalServer:
    """Score a text version by how many ``x`` it holds, plus the case."""

    def score(candidate: Any, case: Any) -> tuple[float, dict[str, Any]]:
        """Count the ``x`` characters."""
        count = str(candidate).count("x")
        return float(count if direction == "maximize" else 10 - count) + (case or 0), {"feedback": f"{count} x"}

    return EvalServer(score, max_evals=max_evals, direction=direction)


class _Model:
    """A fake Proposer model: it adds one ``x`` to the current candidate."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.prompts: list[str] = []

    def __call__(self, prompt: Any) -> str:
        """Answer with the current candidate plus one ``x``."""
        self.prompts.append(str(prompt))
        current = re.search(r"## Current candidate\n```\n(.*?)\n```", str(prompt), re.DOTALL)
        assert current is not None
        return f"```\n{current.group(1)}x\n```"


def _context(model: _Model, run_dir: Path, **fields: Any) -> EngineContext:
    """Return a text run's context."""
    return EngineContext(reflection_lm=model, run_dir=str(run_dir), **fields)


def _settings(task: Task, ctx: EngineContext) -> dict[str, Any]:
    """Give the programs the run folder and the seed, as the registry does."""
    return {"seed": ctx.seed, "run_dir": ctx.run_dir}


def test_best_of_n_samples_from_the_baseline_and_keeps_the_best(tmp_path: Path) -> None:
    """Sample from the baseline until the budget cannot score one more sample."""
    model = _Model()
    engine = ProgramEngine("best_of_n", best_of_n.optimize, settings=_settings)
    result = engine.run(Task(seed_candidate="a", cases=[0, 1]), _server(7), _context(model, tmp_path))
    # Every sample starts from the baseline, so each is "ax"; 3 samples of 2 cases fit in 7 runs.
    assert len(model.prompts) == 3
    assert result.best_candidate == "ax"
    assert result.best_score == 1.5
    assert result.total_evals == 6
    assert result.metadata["engine"] == "best_of_n"


def test_best_of_n_selects_finalists_on_validation(tmp_path: Path) -> None:
    """Re-score the best train samples on the validation split, and report the validation mean."""
    engine = ProgramEngine("best_of_n", best_of_n.optimize, settings=_settings)
    task = Task(seed_candidate="a", cases=[0], valset=[10])
    result = engine.run(task, _server(8), _context(_Model(), tmp_path))
    assert result.best_candidate == "ax"
    assert result.best_score == 11.0
    assert result.metadata["selection_scope"] == "validation"


def test_best_of_n_stops_at_the_stop_score(tmp_path: Path) -> None:
    """Stop sampling once a sample reaches the stop score."""
    model = _Model()
    engine = ProgramEngine("best_of_n", best_of_n.optimize, settings=_settings)
    engine.run(Task(seed_candidate="a", cases=[0]), _server(20), _context(model, tmp_path, stop_at_score=1.0))
    assert len(model.prompts) == 1


def test_validation_finalists_keep_room_for_two_samples() -> None:
    """Plan finalists only when two full train samples still fit."""
    assert best_of_n.validation_finalists(cases=2, val_cases=0, planned=100) == 0
    assert best_of_n.validation_finalists(cases=2, val_cases=3, planned=100) == 3
    assert best_of_n.validation_finalists(cases=2, val_cases=3, planned=7) == 1
    assert best_of_n.validation_finalists(cases=2, val_cases=3, planned=4) == 0


@pytest.mark.parametrize("direction", ["maximize", "minimize"])
def test_gepa_climbs_with_the_pinned_upstream_loop(tmp_path: Path, direction: str) -> None:
    """Run pinned GEPA on the SDK: its proposer is the edit step and its evaluator the run and eval steps."""
    model = _Model()
    engine = ProgramEngine("gepa", gepa.optimize, settings=_settings)
    task = Task(seed_candidate="a", cases=[0, 1])
    result = engine.run(task, _server(30, direction), _context(model, tmp_path))
    assert model.prompts
    assert str(result.best_candidate).count("x") >= 1
    assert result.metadata["selection_scope"] == "validation"
    assert result.total_evals <= 30
    assert not (tmp_path / "gepa" / "gepa_state.bin").exists() or result.total_evals > 0


def test_gepa_with_no_budget_names_no_version(tmp_path: Path) -> None:
    """Return the baseline with no score when the budget is spent before GEPA starts."""
    engine = ProgramEngine("gepa", gepa.optimize, settings=_settings)
    result = engine.run(Task(seed_candidate="a", cases=[0]), _server(0), _context(_Model(), tmp_path))
    assert (result.best_candidate, result.best_score) == ("a", None)
