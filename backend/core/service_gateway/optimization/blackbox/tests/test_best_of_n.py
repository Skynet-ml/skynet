"""Tests for repository Best-of-N, where each sample is one harness step (SKY-1094).

The tests use a fake harness proposer behind ``ctx.propose`` and a fake scorer over tree ids: no box, no network and no paid call.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import litellm
import pytest

from core.constants import PROGRESS_CANDIDATE
from core.exceptions import ServiceError

from .. import best_of_n
from ..best_of_n import BestOfNEngine
from ..harness import GatewayConfig
from ..harness_bridge import hidden_hashes
from ..native_runtime import NativeOptions
from ..protocol import EngineContext, EvalServer, RepoSeed, Task
from ..sandbox_contract import CommandResult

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


def test_a_seed_tree_is_the_start_of_every_sample(tmp_path: Path) -> None:
    """A seed that is a tree of the run is the start of each harness step."""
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
            Task("not a version", cases=list(_CASES)),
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


def test_a_step_that_gives_the_start_tree_back_stops_the_run_and_is_not_scored(tmp_path: Path) -> None:
    """A failed step returns its start tree, so the run stops there and spends no scorer run on that tree."""
    harness = _Harness(["one-tree", _SEED_TREE, "three-tree"])
    scored: list[tuple[Any, Any]] = []

    result = BestOfNEngine().run(
        Task("", cases=list(_CASES)),
        EvalServer(_scorer({"one-tree": 1.0, "three-tree": 9.0}, scored), max_evals=10),
        _context(tmp_path, harness),
    )

    assert len(harness.calls) == 2
    assert [candidate for candidate, _ in scored] == ["one-tree"] * 2
    assert (result.best_candidate, result.best_score) == ("one-tree", 1.0)


def test_a_harness_that_always_fails_spends_no_scorer_run(tmp_path: Path) -> None:
    """A first step that fails ends the run with the unscored seed, not a budget of seed scores."""
    harness = _Harness([_SEED_TREE] * 5)
    scored: list[tuple[Any, Any]] = []

    result = BestOfNEngine().run(
        Task("", cases=list(_CASES)),
        EvalServer(_scorer({_SEED_TREE: 1.0}, scored), max_evals=10),
        _context(tmp_path, harness),
    )

    assert len(harness.calls) == 1
    assert scored == []
    assert result.best_score is None


def test_a_step_slower_than_any_model_client_timeout_still_gives_its_sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step runs in process on the engine's thread, so no model call and no client timeout wraps it."""
    monkeypatch.setattr(litellm, "request_timeout", 0.05)
    monkeypatch.setattr(best_of_n, "reflection_endpoint", lambda _ctx: pytest.fail("A harness step used HTTP."))
    threads: list[threading.Thread] = []

    def slow_step(ctx: EngineContext, task_text: str, tree: str) -> str:
        """Run longer than the client timeout, then give a new tree.

        Args:
            ctx: The engine context.
            task_text: The step's task text.
            tree: The start tree.

        Returns:
            The new tree id.
        """
        threads.append(threading.current_thread())
        time.sleep(0.3)
        return "slow-tree"

    result = BestOfNEngine().run(
        Task("", cases=list(_CASES)),
        EvalServer(_scorer({"slow-tree": 2.0}), max_evals=2),
        _context(tmp_path, _Harness([]), proposer=slow_step),
    )

    assert threads == [threading.current_thread()]
    assert (result.best_candidate, result.best_score) == ("slow-tree", 2.0)


def _box(exit_code: int, commands: list[tuple[str, str]]) -> Any:
    """Return a fake box command that records each command and gives the ``seeded-tree``.

    Args:
        exit_code: The exit code of every command.
        commands: Collects each ``(tree, command)``.

    Returns:
        The fake ``run_command``.
    """

    def run_command(tree: str, command: str, grants: Any = (), **_: Any) -> tuple[CommandResult, str]:
        """Record one command.

        Args:
            tree: The tree the command runs over.
            command: The shell command.
            grants: The grants.
            **_: Other options.

        Returns:
            The command's result and its tree.
        """
        commands.append((tree, command))
        return CommandResult(exit_code=exit_code), "seeded-tree"

    return run_command


_CONTINUOUS_PATCH = "--- a/answer.txt\n+++ b/answer.txt\n@@ -1 +1 @@\n-old\n+new\n"


def test_a_patch_seed_from_a_continuous_run_is_applied_to_the_seed_tree(tmp_path: Path) -> None:
    """A continuous run gives the last best patch; one box applies it, and each sample starts from that tree."""
    harness = _Harness(["one-tree", "two-tree"])
    written: list[tuple[dict[str, bytes], str | None]] = []
    commands: list[tuple[str, str]] = []

    def put_files(files: dict[str, bytes], base_tree_id: str | None = None, **_: Any) -> str:
        """Record one tree write.

        Args:
            files: The file bytes by path.
            base_tree_id: The base tree.
            **_: Other options.

        Returns:
            The written tree id.
        """
        written.append((dict(files), base_tree_id))
        return "patch-file-tree"

    BestOfNEngine().run(
        Task(_CONTINUOUS_PATCH, cases=list(_CASES)),
        EvalServer(_scorer({"one-tree": 1.0, "two-tree": 2.0}), max_evals=4),
        _context(tmp_path, harness, put_files=put_files, run_command=_box(0, commands)),
    )

    [(files, base)] = written
    assert base == _SEED_TREE
    [patch] = files.values()
    assert b"+new" in patch
    [(tree, command)] = commands
    assert tree == "patch-file-tree"
    assert "git apply" in command
    assert [start for _, start in harness.calls] == ["seeded-tree", "seeded-tree"]


def test_a_patch_seed_that_does_not_apply_fails_before_any_step(tmp_path: Path) -> None:
    """A seed patch that ``git apply`` refuses fails the run, so no sample starts from the wrong version."""
    harness = _Harness(["one-tree"])

    with pytest.raises(ServiceError, match="does not apply"):
        BestOfNEngine().run(
            Task(_CONTINUOUS_PATCH, cases=list(_CASES)),
            EvalServer(_scorer({"one-tree": 1.0}), max_evals=2),
            _context(tmp_path, harness, put_files=lambda files, base=None, **_: "t", run_command=_box(1, [])),
        )

    assert harness.calls == []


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
