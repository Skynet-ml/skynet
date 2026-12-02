"""Tests for repository Best-of-N, where each sample is one harness step (SKY-1094).

The tests use a fake harness proposer behind ``ctx.propose`` and a fake scorer over tree ids: no box, no network and no paid call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.constants import PROGRESS_CANDIDATE
from core.exceptions import ServiceError

from ..best_of_n import BestOfNEngine
from ..harness import GatewayConfig
from ..harness_bridge import hidden_hashes
from ..native_runtime import NativeOptions
from ..protocol import EngineContext, EvalServer, RepoSeed, Task

_SEED_TREE = "seed-tree"
_CASES = [{"id": "a"}, {"id": "b"}]


class _Harness:
    """A fake harness step: each call writes the next tree of a fixed list."""

    def __init__(self, trees: list[str], *, fail_at: int | None = None) -> None:
        """Keep the trees that the steps give, in order.

        Args:
            trees: The tree id of each step.
            fail_at: The step that raises, if any.
        """
        self.trees = list(trees)
        self.fail_at = fail_at
        self.calls: list[tuple[str, str]] = []

    def __call__(self, ctx: EngineContext, task_text: str, tree: str) -> str:
        """Record one step and give its tree.

        Args:
            ctx: The engine context.
            task_text: The step's task text.
            tree: The tree the step starts from.

        Returns:
            The step's tree id.

        Raises:
            RuntimeError: At the failing step.
        """
        self.calls.append((task_text, tree))
        if self.fail_at is not None and len(self.calls) - 1 == self.fail_at:
            raise RuntimeError("the harness step failed")
        return self.trees[len(self.calls) - 1]


def _scorer(scores: dict[str, float], scored: list[tuple[Any, Any]] | None = None) -> Any:
    """Return a scorer that gives each tree id its fixed score on every case.

    Args:
        scores: The score of each tree id.
        scored: Collects each ``(candidate, case)`` that the scorer runs on, when given.

    Returns:
        The scorer.
    """

    def score(candidate: Any, case: Any = None) -> tuple[float | None, dict[str, Any]]:
        """Score one tree id.

        Args:
            candidate: The tree id.
            case: The case.

        Returns:
            The tree's score and no side information.
        """
        if scored is not None:
            scored.append((candidate, case))
        return scores[candidate], {}

    return score


def _list_files(tree: str, path: str) -> list[str] | None:
    """List a fake tree: every id that ends with ``tree`` is a tree of the run; any other id is unknown.

    Args:
        tree: The tree id.
        path: The folder in the tree.

    Returns:
        One file name.

    Raises:
        LookupError: For a tree that the run cannot see.
    """
    if not tree.endswith("tree"):
        raise LookupError(tree)
    return ["answer.txt"]


def _context(tmp_path: Path, harness: _Harness, *, seed: RepoSeed | None = None, **extra: Any) -> EngineContext:
    """Return a repository run's context whose model call must never run.

    Args:
        tmp_path: Pytest's temporary folder.
        harness: The fake harness step.
        seed: The run's repository seed; a default seed when not given.
        **extra: More context fields.

    Returns:
        The context.
    """

    def no_model(_prompt: Any) -> str:
        """Fail the test: a repository sample must not call the model directly.

        Args:
            _prompt: The prompt.

        Returns:
            Nothing; it always fails.
        """
        pytest.fail("A repository sample called the model, not the harness.")

    fields: dict[str, Any] = {
        "native_options": NativeOptions("vercel", "model", GatewayConfig("", ""), 1.0, repo={"chunks": []}),
        "repo_seed": seed or RepoSeed(_SEED_TREE, editable_paths=("answer.txt",)),
        "list_files": _list_files,
        "proposer": harness,
        **extra,
    }
    return EngineContext(reflection_lm=no_model, run_dir=str(tmp_path), **fields)


def test_n_samples_make_n_harness_steps_and_the_best_tree_wins(tmp_path: Path) -> None:
    """Each sample is one harness step from the seed tree; upstream scores and keeps the best tree."""
    harness = _Harness(["one-tree", "two-tree", "three-tree"])
    scored: list[tuple[Any, Any]] = []
    server = EvalServer(_scorer({"one-tree": 1.0, "two-tree": 3.0, "three-tree": 2.0}, scored), max_evals=6)

    result = BestOfNEngine().run(Task("", cases=list(_CASES)), server, _context(tmp_path, harness))

    assert len(harness.calls) == 3
    assert {tree for _, tree in harness.calls} == {_SEED_TREE}
    assert [candidate for candidate, _ in scored] == ["one-tree"] * 2 + ["two-tree"] * 2 + ["three-tree"] * 2
    assert (result.best_candidate, result.best_score) == ("two-tree", 3.0)


def test_the_harness_task_names_the_goal_and_the_path_rules_and_never_a_hidden_path(tmp_path: Path) -> None:
    """The task text carries the objective, the background and the visible path rules."""
    harness = _Harness(["one-tree"])
    seed = RepoSeed(
        _SEED_TREE,
        editable_paths=("answer.txt", "secret/key.txt"),
        readonly_paths=("README",),
        constrained_paths=("config.toml",),
        hidden_hashes=hidden_hashes(("secret",)),
    )

    BestOfNEngine().run(
        Task("", objective="longer answer", background="be brief", cases=list(_CASES)),
        EvalServer(_scorer({"one-tree": 1.0}), max_evals=2),
        _context(tmp_path, harness, seed=seed),
    )

    [(text, _)] = harness.calls
    assert "## Objective\nlonger answer" in text
    assert "## Background\nbe brief" in text
    assert "You may change: `answer.txt`." in text
    assert "Do not change: `README`." in text
    assert "rules of the constraints file: `config.toml`." in text
    assert "secret" not in text
    assert "diff" not in text


def test_validation_still_picks_the_winner_among_the_harness_samples(tmp_path: Path) -> None:
    """The top train samples are re-scored on the validation cases, and the best validation mean wins."""
    harness = _Harness(["one-tree", "two-tree", "three-tree", "four-tree"])
    train = {"one-tree": 1.0, "two-tree": 4.0, "three-tree": 3.0, "four-tree": 0.0}
    valid = {"one-tree": 0.0, "two-tree": 1.0, "three-tree": 5.0, "four-tree": 0.0}

    def score(candidate: Any, case: Any = None) -> tuple[float | None, dict[str, Any]]:
        """Score a tree on a train or a validation case.

        Args:
            candidate: The tree id.
            case: The case.

        Returns:
            The tree's score for the case's split.
        """
        return (valid if case["id"] == "v" else train)[candidate], {}

    task = Task("", cases=[{"id": "a"}], valset=[{"id": "v"}])
    result = BestOfNEngine().run(task, EvalServer(score, max_evals=7), _context(tmp_path, harness))

    assert len(harness.calls) == 4
    assert (result.best_candidate, result.best_score) == ("three-tree", 5.0)
    assert result.metadata["selection_scope"] == "validation"


def test_a_seed_tree_from_auto_is_the_start_of_every_sample(tmp_path: Path) -> None:
    """Auto's continuation gives the winner's tree as the seed, and each harness step starts there."""
    harness = _Harness(["one-tree", "two-tree"])

    BestOfNEngine().run(
        Task("winner-tree", cases=list(_CASES)),
        EvalServer(_scorer({"one-tree": 1.0, "two-tree": 2.0}), max_evals=4),
        _context(tmp_path, harness),
    )

    assert [tree for _, tree in harness.calls] == ["winner-tree", "winner-tree"]


def test_a_seed_that_is_not_a_tree_of_the_run_fails_before_any_step(tmp_path: Path) -> None:
    """A seed that the run cannot see fails the run, so no sample starts from the wrong version."""
    harness = _Harness(["one-tree"])

    with pytest.raises(ServiceError, match="not a version of this run"):
        BestOfNEngine().run(
            Task("diff --git a/x b/x", cases=list(_CASES)),
            EvalServer(_scorer({"one-tree": 1.0}), max_evals=2),
            _context(tmp_path, harness),
        )

    assert harness.calls == []


def test_a_failed_harness_step_fails_the_run(tmp_path: Path) -> None:
    """The step's own error ends the run; upstream does not sample again after it."""
    harness = _Harness(["one-tree", "unused-tree"], fail_at=1)

    with pytest.raises(RuntimeError, match="the harness step failed"):
        BestOfNEngine().run(
            Task("", cases=list(_CASES)),
            EvalServer(_scorer({"one-tree": 1.0}), max_evals=6),
            _context(tmp_path, harness),
        )

    assert len(harness.calls) == 2


def test_a_step_that_gives_the_start_tree_back_is_scored_as_that_tree_and_the_run_goes_on(tmp_path: Path) -> None:
    """A failed step returns its start tree, so the sample scores the seed and the next sample still runs."""
    harness = _Harness([_SEED_TREE, "two-tree"])
    scored: list[tuple[Any, Any]] = []

    result = BestOfNEngine().run(
        Task("", cases=list(_CASES)),
        EvalServer(_scorer({_SEED_TREE: 1.0, "two-tree": 2.0}, scored), max_evals=4),
        _context(tmp_path, harness),
    )

    assert len(harness.calls) == 2
    assert [candidate for candidate, _ in scored] == [_SEED_TREE] * 2 + ["two-tree"] * 2
    assert (result.best_candidate, result.best_score) == ("two-tree", 2.0)


def test_each_scored_sample_streams_its_tree_as_a_candidate(tmp_path: Path) -> None:
    """The candidate events carry the harness step's tree id."""
    harness = _Harness(["one-tree", "two-tree"])
    events: list[tuple[str, dict[str, Any]]] = []

    BestOfNEngine().run(
        Task("", cases=list(_CASES)),
        EvalServer(_scorer({"one-tree": 1.0, "two-tree": 2.0}), max_evals=4),
        _context(tmp_path, harness, progress_callback=lambda kind, data: events.append((kind, data))),
    )

    candidates = [data for kind, data in events if kind == PROGRESS_CANDIDATE]
    assert len(candidates) == 2
    assert "one-tree" in str(candidates[0])
    assert "two-tree" in str(candidates[1])


def test_a_repository_run_with_no_harness_step_is_refused(tmp_path: Path) -> None:
    """A repository run off the worker engine loop has no harness step, so it fails before it samples."""
    ctx = _context(tmp_path, _Harness([]), proposer=None)

    with pytest.raises(ServiceError, match="only on the worker engine loop"):
        BestOfNEngine().run(Task("", cases=list(_CASES)), EvalServer(_scorer({}), max_evals=2), ctx)
