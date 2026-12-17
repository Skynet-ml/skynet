"""Tests for the meta-run flag and the hard budget of a program candidate (SKY-1295)."""

from __future__ import annotations

from typing import Any

import pytest

from .. import meta_run
from ..meta_run import MetaRunDisabledError, run_program_candidate
from ..protocol import EngineContext, EvalServer, Task
from ..sdk_runner import OptimizerSdk


def _greedy(sdk: OptimizerSdk) -> None:
    """Edit and run versions forever, so only the budget stops the program.

    Args:
        sdk: The optimizer SDK.
    """
    parent = sdk.input["baseline"]
    while True:
        (made,) = sdk.edit([{"parents": [parent]}])
        parent = made["candidate"]
        sdk.run([{"candidate": parent, "case": 0}])


def _server() -> EvalServer:
    """Return a server that scores a version by its number.

    Returns:
        The server.
    """

    def score(candidate: Any, case: Any) -> tuple[float, dict[str, Any]]:
        """Score ``v<n>`` as ``n``.

        Args:
            candidate: The version.
            case: Not used.

        Returns:
            The score and no side information.
        """
        return float(str(candidate)[1:]), {}

    return EvalServer(score, max_evals=100)


def _context() -> EngineContext:
    """Return a context whose model writes the next version number.

    Returns:
        The context.
    """
    count = [0]

    def model(prompt: Any) -> str:
        """Give ``v<n>`` for the n-th call.

        Args:
            prompt: Not used.

        Returns:
            The reply.
        """
        count[0] += 1
        return f"```\nv{count[0]}\n```"

    return EngineContext(reflection_lm=model, run_dir="/tmp")


def test_flag_ships_off() -> None:
    """Ship the meta-run flag off."""
    assert meta_run.META_RUN_ENABLED is False


def test_meta_run_is_refused_with_the_flag_off() -> None:
    """Refuse a meta-run job before any work while the flag is off."""
    server = _server()
    with pytest.raises(MetaRunDisabledError):
        run_program_candidate(_greedy, Task(seed_candidate="v0", cases=[1]), server, _context(), hard_budget=3)
    assert server.used == 0


def test_meta_run_stops_at_its_hard_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop a program at its hard budget, with the flag on in a test."""
    monkeypatch.setattr(meta_run, "META_RUN_ENABLED", True)
    server = _server()
    outcome = run_program_candidate(_greedy, Task(seed_candidate="v0", cases=[1]), server, _context(), hard_budget=3)
    assert outcome.stopped_on_budget is True
    assert outcome.scorer_runs == 3
    assert server.used == 3
    assert outcome.result.best_candidate == "v3"
    assert outcome.result.best_score == 3.0


def test_meta_run_needs_a_positive_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a hard budget of 0."""
    monkeypatch.setattr(meta_run, "META_RUN_ENABLED", True)
    with pytest.raises(ValueError):
        run_program_candidate(_greedy, Task(seed_candidate="v0", cases=[1]), _server(), _context(), hard_budget=0)
