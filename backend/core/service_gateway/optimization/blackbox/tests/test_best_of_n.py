"""Tests for repository Best-of-N, where each sample is one harness step (SKY-1094).

Most tests use a fake harness proposer behind ``ctx.propose`` and a fake scorer over tree ids. The loop tests use a
real engine loop over a SQLite file, the local object store and local subprocess boxes. No test uses the network or
makes a paid call.
"""

from __future__ import annotations

import dataclasses
import shlex
import threading
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import litellm
import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.billing.budgets import BudgetService
from core.billing.usage_tags import usage_scope
from core.constants import PROGRESS_CANDIDATE
from core.exceptions import ServiceError
from core.models.blackbox import BLACKBOX_HARNESS_CUSTOM, BlackboxProposer
from core.service_gateway.optimization.budget_stop import BudgetReached
from core.storage.models import AgentStepModel, Base, BillingCustomerModel, JobModel
from core.storage.object_store import LocalObjectStore
from core.storage.step_log_store import StepLogStore
from core.storage.tree_store import TreeEntry, TreeStore
from core.storage.workspace_store import WorkspaceStore
from core.worker.actors import User
from core.worker.engine_loop import ROOT_AGENT_ID, EngineLoop

from .. import best_of_n, loop_tools
from ..best_of_n import BestOfNEngine
from ..harness import GatewayConfig
from ..harness_bridge import hidden_hashes
from ..native_runtime import NativeOptions
from ..protocol import EngineContext, EvalServer, RepoSeed, Task
from ..sandbox import LocalSubprocessRuntime, SandboxSpec
from ..sandbox_contract import CommandResult, SandboxSession
from ..tree_sandbox import RuntimeBoxSource

_SEED_TREE = "seed-tree"
# A tree id of the run, in the store's id form, as a task seed gives it.
_WINNER_TREE = "a" * 64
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

    def __call__(self, ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Record one step and give its tree.

        Args:
            ctx: The engine context.
            task_text: The step's task text.
            tree: The tree the step starts from.
            session: Not used; Best-of-N gives no session label.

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
    """List a fake tree: ``_WINNER_TREE`` and every id that ends with ``tree`` are trees of the run.

    Args:
        tree: The tree id.
        path: The folder in the tree.

    Returns:
        One file name.

    Raises:
        LookupError: For a tree that the run cannot see.
    """
    if not tree.endswith("tree") and tree != _WINNER_TREE:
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
    """Each sample is one harness step from the seed tree; the harness loop scores each tree and keeps the best."""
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
        Task(_WINNER_TREE, cases=list(_CASES)),
        EvalServer(_scorer({"one-tree": 1.0, "two-tree": 2.0}), max_evals=4),
        _context(tmp_path, harness),
    )

    assert [tree for _, tree in harness.calls] == [_WINNER_TREE, _WINNER_TREE]


def test_a_tree_id_that_the_run_cannot_see_fails_before_any_step(tmp_path: Path) -> None:
    """A seed in the tree id form that the run cannot see fails the run; it is never read as a patch."""
    harness = _Harness(["one-tree"])
    commands: list[tuple[str, str]] = []

    with pytest.raises(ServiceError, match="not a version of this run"):
        BestOfNEngine().run(
            Task("b" * 64, cases=list(_CASES)),
            EvalServer(_scorer({"one-tree": 1.0}), max_evals=2),
            _context(tmp_path, harness, put_files=lambda files, base=None, **_: "t", run_command=_box(0, commands)),
        )

    assert harness.calls == []
    assert commands == []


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
    """The step's own error ends the run; the harness loop does not sample again after it."""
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

    def slow_step(ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Run longer than the client timeout, then give a new tree.

        Args:
            ctx: The engine context.
            task_text: The step's task text.
            tree: The start tree.
            session: Not used.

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

    listed: list[str] = []

    def list_files(tree: str, path: str) -> list[str]:
        """Record a tree call; a patch seed must never reach one.

        Args:
            tree: The tree id.
            path: The folder in the tree.

        Returns:
            One file name.
        """
        listed.append(tree)
        return ["answer.txt"]

    BestOfNEngine().run(
        Task(_CONTINUOUS_PATCH, cases=list(_CASES)),
        EvalServer(_scorer({"one-tree": 1.0, "two-tree": 2.0}), max_evals=4),
        _context(tmp_path, harness, put_files=put_files, run_command=_box(0, commands), list_files=list_files),
    )

    assert listed == []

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


def test_no_harness_step_starts_when_the_budget_cannot_score_all_its_cases(tmp_path: Path) -> None:
    """With 2 cases and 7 scorer runs, three samples fit; a fourth paid step would lose its sample, so it never runs."""
    harness = _Harness(["one-tree", "two-tree", "three-tree", "four-tree"])
    scored: list[tuple[Any, Any]] = []

    result = BestOfNEngine().run(
        Task("", cases=list(_CASES)),
        EvalServer(
            _scorer({"one-tree": 1.0, "two-tree": 2.0, "three-tree": 3.0, "four-tree": 4.0}, scored), max_evals=7
        ),
        _context(tmp_path, harness),
    )

    assert len(harness.calls) == 3
    assert len(scored) == 6
    assert (result.best_candidate, result.best_score) == ("three-tree", 3.0)


def test_the_stop_score_ends_the_harness_samples(tmp_path: Path) -> None:
    """The first sample that reaches the stop score ends the run; no later step runs."""
    harness = _Harness(["one-tree", "two-tree", "three-tree"])

    result = BestOfNEngine().run(
        Task("", cases=list(_CASES)),
        EvalServer(_scorer({"one-tree": 1.0, "two-tree": 3.0, "three-tree": 9.0}), max_evals=10),
        _context(tmp_path, harness, stop_at_score=2.0),
    )

    assert len(harness.calls) == 2
    assert (result.best_candidate, result.best_score) == ("two-tree", 3.0)


def test_a_budget_that_runs_out_in_a_sample_keeps_the_best_complete_sample(tmp_path: Path) -> None:
    """Another lane spends the shared budget while a sample is scored; that partial sample does not win."""
    harness = _Harness(["one-tree", "two-tree", "three-tree"])
    server: EvalServer

    def score(candidate: Any, case: Any = None) -> tuple[float | None, dict[str, Any]]:
        """Score a tree; the first case of the second sample spends the rest of the budget.

        Args:
            candidate: The tree id.
            case: The case.

        Returns:
            The tree's score.
        """
        if candidate == "two-tree":
            while server.remaining > 0:
                server.charge(None, 0.0)
        return {"one-tree": 1.0, "two-tree": 9.0}[candidate], {}

    server = EvalServer(score, max_evals=10)
    result = BestOfNEngine().run(Task("", cases=list(_CASES)), server, _context(tmp_path, harness))

    assert len(harness.calls) == 2
    assert (result.best_candidate, result.best_score) == ("one-tree", 1.0)


def test_a_platform_budget_stop_keeps_the_best_harness_sample(tmp_path: Path) -> None:
    """The wallet stops the run in the second sample; the stop carries the first sample as its result."""
    harness = _Harness(["one-tree", "two-tree", "three-tree"])

    def score(candidate: Any, case: Any = None) -> tuple[float | None, dict[str, Any]]:
        """Score a tree; the second sample hits the platform budget.

        Args:
            candidate: The tree id.
            case: The case.

        Returns:
            The tree's score.

        Raises:
            BudgetReached: For the second sample.
        """
        if candidate == "two-tree":
            raise BudgetReached("budget")
        return 1.0, {}

    with pytest.raises(BudgetReached) as stop:
        BestOfNEngine().run(Task("", cases=list(_CASES)), EvalServer(score, max_evals=10), _context(tmp_path, harness))

    assert len(harness.calls) == 2
    assert stop.value.result is not None
    assert (stop.value.result.best_candidate, stop.value.result.best_score) == ("one-tree", 1.0)
    assert stop.value.evidence["selection_scope"] == "training"


def test_a_step_that_cannot_reserve_its_spend_keeps_the_best_scored_sample(tmp_path: Path) -> None:
    """Samples 1 and 2 score; the third step's lease is refused, and the stop carries the best of the first two."""
    trees = ["one-tree", "two-tree"]
    calls: list[str] = []

    def harness(ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Give the next tree; the third step cannot reserve its spend.

        Args:
            ctx: The engine context.
            task_text: The step's task text.
            tree: The tree the step starts from.
            session: Not used.

        Returns:
            The step's tree id.

        Raises:
            BudgetReached: For the third step.
        """
        calls.append(tree)
        if len(calls) == 3:
            raise BudgetReached("lease refused")
        return trees[len(calls) - 1]

    with pytest.raises(BudgetReached) as stop:
        BestOfNEngine().run(
            Task("", cases=list(_CASES)),
            EvalServer(_scorer({"one-tree": 0.8, "two-tree": 0.5}), max_evals=10),
            _context(tmp_path, _Harness([]), proposer=harness),
        )

    assert len(calls) == 3
    assert stop.value.result is not None
    assert (stop.value.result.best_candidate, stop.value.result.best_score) == ("one-tree", 0.8)
    assert stop.value.evidence["selection_scope"] == "training"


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


_RUN_ID = "run-1"
_SPEC = SandboxSpec(lifetime_seconds=60, allowed_hosts=(), operation_key="op")
_METRIC = "wc -c < outputs/answer.txt"
_HIDDEN_PATHS = ("metric_secret.txt",)


class _WorkerDiedError(BaseException):
    """The worker dies in a harness step: like a kill, no handler of ``Exception`` sees it."""


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Yield a SQLite file engine with a funded wallet for ``alice`` and the running job ``run-1``.

    Args:
        tmp_path: Pytest's temporary folder.

    Yields:
        The engine.
    """
    database = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}", connect_args={"timeout": 30})
    Base.metadata.create_all(database)
    with Session(database) as session:
        session.add(
            BillingCustomerModel(
                username="alice", stripe_customer_id="local-alice", balance_cents=10_000, grant_remaining=0
            )
        )
        session.add(JobModel(optimization_id=_RUN_ID, username="alice", status="running", execution_generation=1))
        session.commit()
    yield database
    database.dispose()


@pytest.fixture
def step_log(engine: Engine, tmp_path: Path) -> Iterator[StepLogStore]:
    """Yield a step log with a short flush window, since each step waits until it is durable.

    Args:
        engine: The database.
        tmp_path: Pytest's temporary folder.

    Yields:
        The step log.
    """
    store = StepLogStore(engine, LocalObjectStore(tmp_path / "objects"), "worker-1", flush_window_seconds=0.02)
    yield store
    store.close()


@pytest.fixture
def trees(step_log: StepLogStore) -> TreeStore:
    """Return a tree store over the step log.

    Args:
        step_log: The step log.

    Returns:
        The tree store.
    """
    return TreeStore(step_log)


@pytest.fixture
def owner(engine: Engine) -> tuple[User, int]:
    """Return alice with a run budget on her workspace, and the budget's generation.

    Args:
        engine: The database.

    Returns:
        The user and the budget generation.
    """
    budgets = BudgetService(engine=engine)
    budget = budgets.create("alice", 1_000, idempotency_key="workspace-budget")
    budget = budgets.attach_to_job(budget.id, "alice", _RUN_ID, expected_revision=budget.revision)
    alice = User("alice", engine=engine, budgets=budgets)
    WorkspaceStore(engine).set_budget(alice.workspace().id, budget.id)
    return alice, budget.generation


class _CountingSource(RuntimeBoxSource):
    """Open a local box for each acquire, and count the boxes that each agent opened."""

    def __init__(self, opened: Counter[str]) -> None:
        """Bind the source to the shared counter.

        Args:
            opened: The boxes opened, by agent id.
        """
        super().__init__(LocalSubprocessRuntime(), _SPEC)
        self._opened = opened

    def acquire(self, agent_id: str, grants: Any) -> SandboxSession:
        """Open a box and count it.

        Args:
            agent_id: The agent that runs the step.
            grants: The step's grants.

        Returns:
            The box.
        """
        self._opened[agent_id] += 1
        return super().acquire(agent_id, grants)


class _LoopHarness:
    """A fake harness step on the loop: each call writes the next answer in one committed command step."""

    def __init__(self, answers: list[str], *, die_at: int | None = None) -> None:
        """Keep the answers that the steps write, in order.

        Args:
            answers: The answer of each step.
            die_at: The index of the call in which the worker dies; ``None`` never dies.
        """
        self.answers = answers
        self.die_at = die_at
        self.calls = 0

    def __call__(self, ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Write the next answer over the start tree.

        Args:
            ctx: The engine context.
            task_text: Not used.
            tree: The tree the step starts from.
            session: Not used; Best-of-N gives no session label.

        Returns:
            The tree after the step.

        Raises:
            _WorkerDiedError: In the call at ``die_at``.
        """
        if self.calls == self.die_at:
            raise _WorkerDiedError
        answer = self.answers[self.calls]
        self.calls += 1
        assert ctx.run_command is not None
        _, after = ctx.run_command(tree, f"printf %s {shlex.quote(answer)} > answer.txt", ())
        return after


def _file_tree(trees: TreeStore, files: dict[str, str]) -> str:
    """Store flat files as one tree.

    Args:
        trees: The tree store.
        files: The file text by name.

    Returns:
        The tree id.
    """
    return trees.put_tree(
        _RUN_ID, [TreeEntry(name, "file", trees.put_blob(_RUN_ID, text.encode())) for name, text in files.items()]
    )


def _engine_loop(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    *,
    generation: int,
) -> tuple[EngineLoop, Counter[str]]:
    """Start the run at a generation and build a loop over local boxes.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        generation: The job's execution generation.

    Returns:
        The loop and its count of opened boxes by agent id.
    """
    user, budget_generation = owner
    run = user.workspace().start_run(
        _RUN_ID,
        step_log=step_log,
        execution_generation=generation,
        budget_generation=budget_generation,
        grant_list_id="grants-1",
        chunk_cents=10,
        lease_slices=4,
    )
    opened: Counter[str] = Counter()
    loop = EngineLoop(
        run,
        engine=engine,
        trees=trees,
        candidates=_CountingSource(opened),
        metrics=_CountingSource(opened),
        model=lambda prompt, tools: pytest.fail("a repository Best-of-N sample makes no model call of its own"),
        model_max_cents=2,
        run_dir=tmp_path / f"loop-{generation}",
        hidden_hashes=hidden_hashes(_HIDDEN_PATHS),
    )
    return loop, opened


def _run_on_loop(loop: EngineLoop, repo_tree: str, metric_tree: str, harness: _LoopHarness, seed: str = "") -> Any:
    """Run repository Best-of-N on the loop, with two cases and room for two samples.

    Args:
        loop: The engine loop.
        repo_tree: The repository seed tree.
        metric_tree: The metric's tree.
        harness: The fake harness step.
        seed: The run's seed: empty, or a patch from a continuous run.

    Returns:
        The engine's result.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Measure the sample tree's answer in a metric box.

        Args:
            loop: The engine loop.
            candidate: The sample's tree id.
            case: Not used.

        Returns:
            The answer's length and no side information.
        """
        return loop.score(str(candidate), metric_tree, _METRIC), {}

    repo_seed = RepoSeed(repo_tree, editable_paths=("answer.txt",), hidden_hashes=hidden_hashes(_HIDDEN_PATHS))
    ctx = loop.context(
        native_options=NativeOptions("vercel", "model", GatewayConfig("", ""), 1.0),
        repo_seed=repo_seed,
        proposer=harness,
    )
    return BestOfNEngine().run(
        Task(seed, objective="longer answer", cases=list(_CASES)), loop.server(score, max_evals=4), ctx
    )


def _steps(engine: Engine, agent_id: str = ROOT_AGENT_ID) -> list[tuple[str, int]]:
    """Return an agent's committed steps.

    Args:
        engine: The database.
        agent_id: The agent.

    Returns:
        ``(kind, execution_generation)`` for each step, in order.
    """
    with Session(engine) as session:
        rows = session.execute(
            select(AgentStepModel.kind, AgentStepModel.execution_generation)
            .where(AgentStepModel.run_id == _RUN_ID, AgentStepModel.agent_id == agent_id)
            .order_by(AgentStepModel.seq)
        )
        return [(row.kind, row.execution_generation) for row in rows]


def test_a_killed_repository_run_resumes_and_repeats_no_committed_sample(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Kill the worker in the second harness step, then resume on a new generation.

    The seed-patch command, the first harness step and its scorer steps come back from the log with no box.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    repo_tree = _file_tree(trees, {"answer.txt": "old\n", "metric_secret.txt": "hidden"})
    metric_tree = _file_tree(trees, {"metric.txt": "len"})
    first, first_opened = _engine_loop(owner, engine, step_log, trees, tmp_path, generation=1)
    first_harness = _LoopHarness(["aa", "unused"], die_at=1)
    with pytest.raises(_WorkerDiedError):
        _run_on_loop(first, repo_tree, metric_tree, first_harness, _CONTINUOUS_PATCH)
    # One seed-patch command, one harness command and two metric commands.
    one_sample = ["command"] * 4
    assert [kind for kind, _ in _steps(engine)] == one_sample
    assert sum(first_opened.values()) == 4

    with Session(engine) as session:
        session.execute(update(JobModel).where(JobModel.optimization_id == _RUN_ID).values(execution_generation=2))
        session.commit()
    loop, opened = _engine_loop(owner, engine, step_log, trees, tmp_path, generation=2)
    harness = _LoopHarness(["aa", "bbbb"])
    result = _run_on_loop(loop, repo_tree, metric_tree, harness, _CONTINUOUS_PATCH)

    assert result.best_score == 4.0
    assert harness.calls == 2
    # Only the second harness step and its two metric commands open a box.
    assert sum(opened.values()) == 3
    steps = _steps(engine)
    assert [kind for kind, _ in steps] == one_sample + ["command"] * 3
    assert [generation for _, generation in steps] == [1] * 4 + [2] * 3


def test_a_best_of_n_lane_commits_its_harness_and_scorer_steps_to_its_own_agent(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The harness step runs in the engine's own thread, so its steps go to the lane's agent.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    repo_tree = _file_tree(trees, {"answer.txt": "old\n", "metric_secret.txt": "hidden"})
    metric_tree = _file_tree(trees, {"metric.txt": "len"})
    loop, opened = _engine_loop(owner, engine, step_log, trees, tmp_path, generation=1)
    lane = f"{ROOT_AGENT_ID}/explore-best_of_n"

    with usage_scope(lane="explore-best_of_n"):
        result = _run_on_loop(loop, repo_tree, metric_tree, _LoopHarness(["aa", "bbbb"]))

    assert result.best_score == 4.0
    assert [kind for kind, _ in _steps(engine, lane)] == ["command"] * 6
    assert sum(opened.values()) == 6
    assert _steps(engine) == []


def test_a_patched_seed_gets_the_proposer_setup_output_once_and_no_sample_keeps_it(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The real harness proposer runs ``[proposer] setup`` over the patched seed once, before its first sample.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    repo_tree = _file_tree(trees, {"answer.txt": "old\n", "metric_secret.txt": "hidden"})
    metric_tree = _file_tree(trees, {"metric.txt": "len"})
    loop, _ = _engine_loop(owner, engine, step_log, trees, tmp_path, generation=1)
    options = NativeOptions(
        "vercel",
        "model",
        GatewayConfig("", ""),
        1.0,
        # The agent fails when the setup output is missing, so a sample exists only over the setup base.
        proposer=BlackboxProposer(
            harness=BLACKBOX_HARNESS_CUSTOM, run_command="test -f deps/lib || exit 9; printf r >> answer.txt"
        ),
        repo={"file_proposer": True, "proposer_setup": ["sh", "-c", "mkdir deps && echo x > deps/lib"]},
    )
    repo_seed = RepoSeed(repo_tree, editable_paths=("answer.txt",), hidden_hashes=hidden_hashes(_HIDDEN_PATHS))
    ctx = loop.context(native_options=options, repo_seed=repo_seed, proposer=loop_tools.HarnessProposer())
    commands: list[str] = []
    assert ctx.run_command is not None
    run_command = ctx.run_command

    def counted(tree: str, command: str, grants: Any, **kwargs: Any) -> tuple[CommandResult, str]:
        """Record each command, then run it on the loop.

        Args:
            tree: The start tree.
            command: The shell command.
            grants: The box's grants.
            **kwargs: The loop's other command arguments.

        Returns:
            The command's result and the tree after it.
        """
        commands.append(command)
        return run_command(tree, command, grants, **kwargs)

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Measure the sample tree's answer in a metric box.

        Args:
            loop: The engine loop.
            candidate: The sample's tree id.
            case: Not used.

        Returns:
            The answer's length and no side information.
        """
        return loop.score(str(candidate), metric_tree, _METRIC), {}

    result = BestOfNEngine().run(
        Task(_CONTINUOUS_PATCH, objective="longer answer", cases=list(_CASES)),
        loop.server(score, max_evals=4),
        dataclasses.replace(ctx, run_command=counted),
    )

    # "new\nr": the patched seed's answer and the agent's edit, which needs the setup output.
    assert result.best_score == 5.0
    # Once over the seed and once over the patched seed; the second sample reuses the patched seed's base.
    assert sum("mkdir deps" in command for command in commands) == 2
    assert loop.list_files(str(result.best_candidate), "") == ["answer.txt"]
