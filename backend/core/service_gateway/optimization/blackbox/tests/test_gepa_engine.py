"""Tests for GEPA: batch scoring (SKY-429), and candidate writes as harness steps (SKY-1093).

On the loop GEPA writes each version with one ``ctx.propose`` harness step. The tests use
a fake ``propose``, or a real engine loop over a SQLite file, the local-filesystem object
store and local subprocess boxes: no network, no sandbox service and no paid call.
"""

from __future__ import annotations

import contextvars
import dataclasses
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import litellm
import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.billing.budgets import BudgetService
from core.exceptions import ServiceError
from core.models.blackbox import BlackboxProposer
from core.storage.models import AgentStepModel, Base, BillingCustomerModel, JobModel
from core.storage.object_store import LocalObjectStore
from core.storage.step_log_store import StepLogStore
from core.storage.tree_store import TreeEntry, TreeStore
from core.storage.workspace_store import WorkspaceStore
from core.worker.actors import User
from core.worker.engine_loop import (
    ROOT_AGENT_ID,
    EngineLoop,
    LoopStoppedError,
)

from ...budget_stop import BudgetReached
from .. import gepa_engine as gepa_mod
from .. import upstream as upstream_mod
from ..gepa_engine import GepaEngine
from ..harness import GatewayConfig
from ..harness_bridge import hidden_hashes
from ..native_runtime import NativeOptions
from ..protocol import BudgetExhaustedError, EvalServer, ModelReply, RepoSeed, Result, Task
from ..sandbox import LocalSubprocessRuntime, SandboxSpec
from ..sandbox_contract import SandboxSession
from ..tree_sandbox import RuntimeBoxSource
from .mocks import make_ctx

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")
_CALLER_TAG: contextvars.ContextVar[str | None] = contextvars.ContextVar("caller_tag", default=None)


def _pairs(count: int) -> list[tuple[str, dict[str, int]]]:
    """Build one GEPA batch of ``count`` pairs on the same version.

    Args:
        count: Number of cases.

    Returns:
        The ``(candidate, case)`` pairs.
    """
    return [("hello world", {"i": index}) for index in range(count)]


def _run_batch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    server: EvalServer,
    pairs: list[tuple[Any, Any]],
    **ctx_overrides: Any,
) -> tuple[list[tuple[float, dict[str, Any]]], Any]:
    """Run the GEPA engine with a fake ``optimize_anything`` that scores one batch.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Run directory.
        server: The budgeted scorer.
        pairs: The batch to send through ``batch_evaluator``.
        **ctx_overrides: Extra ``EngineContext`` fields, such as ``check_budget``.

    Returns:
        The batch results and the engine's result.
    """
    captured: dict[str, Any] = {}

    def fake_optimize_anything(**kwargs: Any) -> None:
        """Score one batch the way GEPA would, then report no result.

        Args:
            **kwargs: The engine's ``optimize_anything`` arguments.
        """
        token = _CALLER_TAG.set("caller")
        try:
            captured["results"] = kwargs["batch_evaluator"](pairs)
        finally:
            _CALLER_TAG.reset(token)

    monkeypatch.setattr(gepa_mod, "optimize_anything", fake_optimize_anything)
    task = Task(seed_candidate="hello world", objective="more vowels", cases=[case for _, case in pairs])
    result = GepaEngine().run(task, server, make_ctx(str(tmp_path), **ctx_overrides))
    return captured["results"], result


class _InFlightScorer:
    """Scorer that records how many calls overlap and holds each call until ``limit`` calls overlap.

    Args:
        limit: The overlap each call waits for before it returns.
        wait_seconds: The longest time one call waits for that overlap.
    """

    def __init__(self, limit: int, wait_seconds: float = 2.0) -> None:
        """Create the scorer.

        Args:
            limit: The overlap each call waits for before it returns.
            wait_seconds: The longest time one call waits for that overlap.
        """
        self.limit = limit
        self.wait_seconds = wait_seconds
        self.in_flight = 0
        self.max_in_flight = 0
        self.calls = 0
        self.threads: set[int] = set()
        self._condition = threading.Condition()

    def __call__(self, candidate: Any, case: Any = None) -> tuple[float, dict[str, Any]]:
        """Count this call while it runs, and score the case by its index.

        Args:
            candidate: The version.
            case: The case.

        Returns:
            The case index as a score, and side information.
        """
        with self._condition:
            self.in_flight += 1
            self.calls += 1
            self.threads.add(threading.get_ident())
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self._condition.notify_all()
            self._condition.wait_for(lambda: self.in_flight >= self.limit, timeout=self.wait_seconds)
            self.in_flight -= 1
        return float(case["i"]), {"feedback": f"case {case['i']}"}


def test_a_batch_scores_on_the_caller_thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A batch scores every case on the caller thread, one at a time.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Run directory.
    """
    scorer = _InFlightScorer(limit=2, wait_seconds=0.01)
    server = EvalServer(scorer, max_evals=16)

    _run_batch(monkeypatch, tmp_path, server, _pairs(4))

    assert scorer.max_in_flight == 1
    assert scorer.threads == {threading.get_ident()}


def test_a_budget_stop_starts_no_queued_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A budget stop in one call ends the batch: queued cases are never scored.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Run directory.
    """
    stop = threading.Event()
    calls: list[Any] = []

    def stopping(candidate: Any, case: Any = None) -> tuple[float, dict[str, Any]]:
        """Ask for a stop once the first case is scored.

        Args:
            candidate: The version.
            case: The case.

        Returns:
            A constant score and side information.
        """
        calls.append(case)
        stop.set()
        return 0.5, {"feedback": "ok"}

    def check_budget() -> None:
        """Raise a budget stop once a case asked for one.

        Raises:
            BudgetReached: After the first scored case.
        """
        if stop.is_set():
            raise BudgetReached

    server = EvalServer(stopping, max_evals=16)

    with pytest.raises(BudgetReached):
        _run_batch(monkeypatch, tmp_path, server, _pairs(6), check_budget=check_budget)

    assert 1 <= len(calls) <= 2


def test_an_exhausted_server_ends_the_batch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """When the scorer-run budget runs out mid-batch, the run returns the seed after the budgeted calls.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Run directory.
    """
    calls: list[Any] = []

    def counting(candidate: Any, case: Any = None) -> tuple[float, dict[str, Any]]:
        """Score every case the same and count the calls.

        Args:
            candidate: The version.
            case: The case.

        Returns:
            A constant score and side information.
        """
        calls.append(case)
        return 0.5, {"feedback": "ok"}

    server = EvalServer(counting, max_evals=2)
    captured: dict[str, Any] = {}

    def fake_optimize_anything(**kwargs: Any) -> None:
        """Send a batch larger than the scorer-run budget.

        Args:
            **kwargs: The engine's ``optimize_anything`` arguments.
        """
        captured["results"] = kwargs["batch_evaluator"](_pairs(6))

    monkeypatch.setattr(gepa_mod, "optimize_anything", fake_optimize_anything)
    task = Task(seed_candidate="hello world", objective="more vowels", cases=[case for _, case in _pairs(6)])

    result = GepaEngine().run(task, server, make_ctx(str(tmp_path)))

    assert "results" not in captured
    assert result.best_candidate == "hello world"
    assert server.used == 2
    assert len(calls) == 2


_RUN_ID = "run-1"
_BOX_SPEC = SandboxSpec(lifetime_seconds=60, allowed_hosts=(), operation_key="op")
_CASES = [{"case": 0}, {"case": 1}]
_OPTIONS = NativeOptions(
    runtime="docker",
    model="m",
    gateway=_GATEWAY,
    max_token_cost=None,
    repo={"editable_paths": ["answer.txt"], "readonly_paths": [], "constrained": False},
)


class _Stores:
    """The database, step log and tree store of one run."""

    def __init__(self, folder: Path) -> None:
        """Create the database with a funded wallet for ``alice`` and the running job.

        Args:
            folder: Where the database and the objects live.
        """
        folder.mkdir(parents=True, exist_ok=True)
        self.engine: Engine = create_engine(f"sqlite:///{folder / 'db.sqlite'}", connect_args={"timeout": 30})
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(
                BillingCustomerModel(
                    username="alice", stripe_customer_id="local-alice", balance_cents=10_000, grant_remaining=0
                )
            )
            session.add(JobModel(optimization_id=_RUN_ID, username="alice", status="running", execution_generation=1))
            session.commit()
        self.step_log = StepLogStore(
            self.engine, LocalObjectStore(folder / "objects"), "worker-1", flush_window_seconds=0.02
        )
        self.trees = TreeStore(self.step_log)
        budgets = BudgetService(engine=self.engine)
        budget = budgets.create("alice", 1_000, idempotency_key="workspace-budget")
        budget = budgets.attach_to_job(budget.id, "alice", _RUN_ID, expected_revision=budget.revision)
        self.user = User("alice", engine=self.engine, budgets=budgets)
        WorkspaceStore(self.engine).set_budget(self.user.workspace().id, budget.id)
        self.budget_generation = budget.generation

    def tree(self, name: str, text: str) -> str:
        """Store one file as a tree.

        Args:
            name: The file name.
            text: The file text.

        Returns:
            The tree id.
        """
        blob = self.trees.put_blob(_RUN_ID, text.encode())
        return self.trees.put_tree(_RUN_ID, [TreeEntry(name, "file", blob)])

    def steps(self) -> list[tuple[int, str, int]]:
        """Return the root agent's committed steps.

        Returns:
            ``(seq, kind, execution_generation)`` for each step, in order.
        """
        with Session(self.engine) as session:
            rows = session.execute(
                select(AgentStepModel.seq, AgentStepModel.kind, AgentStepModel.execution_generation)
                .where(AgentStepModel.run_id == _RUN_ID, AgentStepModel.agent_id == ROOT_AGENT_ID)
                .order_by(AgentStepModel.seq)
            )
            return [(row.seq, row.kind, row.execution_generation) for row in rows]

    def new_generation(self) -> None:
        """Move the job to generation 2, as the orphan sweep does after a worker dies."""
        with Session(self.engine) as session:
            session.execute(update(JobModel).where(JobModel.optimization_id == _RUN_ID).values(execution_generation=2))
            session.commit()

    def close(self) -> None:
        """Close the step log and the database."""
        self.step_log.close()
        self.engine.dispose()


@pytest.fixture
def stores(tmp_path: Path) -> Iterator[_Stores]:
    """Yield the stores of one run.

    Args:
        tmp_path: Pytest's temporary folder.

    Yields:
        The stores.
    """
    created = _Stores(tmp_path / "stores")
    yield created
    created.close()


def _store(trees: TreeStore, files: dict[str, bytes]) -> str:
    """Store files as a tree straight in the tree store, as the caller of a loop stores a seed.

    ``put_files`` refuses a hidden path, so a seed that holds one is written here.

    Args:
        trees: The tree store.
        files: The file bytes by ``/``-separated path.

    Returns:
        The tree id.
    """
    root: dict[str, Any] = {}
    for path, data in files.items():
        *folders, name = path.split("/")
        level = root
        for folder in folders:
            level = level.setdefault(folder, {})
        level[name] = data

    def put(level: dict[str, Any]) -> str:
        """Store one folder and the folders below it.

        Args:
            level: The folder's entries by name: a nested folder, or the file bytes.

        Returns:
            The folder's tree id.
        """
        return trees.put_tree(
            _RUN_ID,
            [
                TreeEntry(name, "tree", put(value))
                if isinstance(value, dict)
                else TreeEntry(name, "file", trees.put_blob(_RUN_ID, value))
                for name, value in level.items()
            ],
        )

    return put(root)


class _WorkerDiedError(BaseException):
    """The worker dies in the middle of a model call: like a kill, no handler of ``Exception`` sees it."""


class _CountingSource(RuntimeBoxSource):
    """Open a local box for each acquire, and count the boxes that are open now and in total."""

    def __init__(self, counter: dict[str, int]) -> None:
        """Bind the source to a shared counter.

        Args:
            counter: Holds ``open`` and ``opened``.
        """
        super().__init__(LocalSubprocessRuntime(), _BOX_SPEC)
        self.counter = counter

    def acquire(self, agent_id: str, grants: Any) -> SandboxSession:
        """Open a box and count it.

        Args:
            agent_id: The agent that runs the step.
            grants: The step's grants.

        Returns:
            The box.
        """
        box = super().acquire(agent_id, grants)
        self.counter["open"] += 1
        self.counter["opened"] += 1
        return box

    def release(self, box: SandboxSession, healthy: bool) -> None:
        """Close the box and count it as closed.

        Args:
            box: The box.
            healthy: Whether the step finished.
        """
        try:
            super().release(box, healthy)
        finally:
            self.counter["open"] -= 1


class _RepoHarness:
    """A fake harness step on a real loop: it runs one command that adds an ``x`` to ``answer.txt``."""

    def __init__(self, loop: EngineLoop, counter: dict[str, int], die_at: int | None = None) -> None:
        """Bind the harness to the loop and the box counter.

        Args:
            loop: The engine loop whose command steps the harness commits.
            counter: The box counter.
            die_at: The index of the step after whose commit the worker dies; ``None`` never dies.
        """
        self.loop = loop
        self.counter = counter
        self.die_at = die_at
        self.calls = 0
        self.tasks: list[str] = []

    def __call__(self, ctx: Any, task: str, tree_id: str, **_: Any) -> str:
        """Edit the tree with one committed command step.

        Args:
            ctx: The engine context, not used.
            task: The task text of the step.
            tree_id: The parent tree.
            **_: The step's session, not used.

        Returns:
            The edited tree.

        Raises:
            _WorkerDiedError: After the step at ``die_at`` commits.
        """
        self.tasks.append(task)
        _result, new_tree = self.loop.run(tree_id, "printf x >> answer.txt")
        if self.calls == self.die_at:
            raise _WorkerDiedError
        self.calls += 1
        return new_tree


def _repo_run(
    stores: _Stores, run_dir: Path, *, generation: int, die_at: int | None = None
) -> tuple[Result, _RepoHarness, dict[str, int], EngineLoop]:
    """Run repository GEPA on an engine loop over local boxes and the fake harness.

    Args:
        stores: The run's stores.
        run_dir: The loop's local folder.
        generation: The job's execution generation.
        die_at: The harness step after which the worker dies.

    Returns:
        The result, the harness, the box counter and the loop.
    """
    run = stores.user.workspace().start_run(
        _RUN_ID,
        step_log=stores.step_log,
        execution_generation=generation,
        budget_generation=stores.budget_generation,
        grant_list_id="grants-1",
        chunk_cents=10,
        lease_slices=4,
    )
    counter = {"open": 0, "opened": 0}
    loop = EngineLoop(
        run,
        engine=stores.engine,
        trees=stores.trees,
        candidates=_CountingSource(counter),
        metrics=_CountingSource(counter),
        model=_no_model,
        model_max_cents=2,
        run_dir=run_dir,
    )
    harness = _RepoHarness(loop, counter, die_at=die_at)
    metric_tree = stores.tree("metric.txt", "len")

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Measure ``answer.txt`` of one version in a metric box.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: Not used.

        Returns:
            The length of ``answer.txt`` and some feedback.
        """
        return loop.score(str(candidate), metric_tree, "wc -c < outputs/answer.txt"), {"feedback": "make it longer"}

    seed = RepoSeed(stores.tree("answer.txt", "a\n"), editable_paths=("answer.txt",))
    ctx = loop.context(native_options=_OPTIONS, repo_seed=seed, proposer=harness)
    result = GepaEngine().run(Task("", cases=list(_CASES)), loop.server(score, max_evals=24), ctx)
    return result, harness, counter, loop


def _no_model(prompt: Any, tools: Any = None) -> ModelReply:
    """Fail the test: on the loop every GEPA candidate write is a harness step, so no model call is made.

    Args:
        prompt: Not used.
        tools: Not used.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("GEPA called the loop's model outside a harness step")


def test_a_repository_run_writes_each_version_with_one_harness_step(stores: _Stores, tmp_path: Path) -> None:
    """Run repository GEPA on the loop: each proposal is one harness step, and GEPA makes no model call.

    Args:
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    result, harness, counter, loop = _repo_run(stores, tmp_path / "loop", generation=1)

    answer = loop.read_file(str(result.best_candidate), "answer.txt")
    assert answer is not None
    assert answer.startswith(b"a\nxx")
    assert result.best_score == len(answer)
    assert harness.calls > 1
    assert counter["open"] == 0
    kinds = [kind for _, kind, _ in stores.steps()]
    assert "model" not in kinds
    assert [seq for seq, _, _ in stores.steps()] == list(range(len(kinds)))
    assert all(task.startswith("You are improving a code repository.") for task in harness.tasks)
    assert "make it longer" in harness.tasks[0]


def test_a_killed_repository_run_resumes_to_the_population_of_a_clean_run(stores: _Stores, tmp_path: Path) -> None:
    """Kill the worker after the second harness step commits, and resume it in the same folder.

    Args:
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    clean_stores = _Stores(tmp_path / "clean")
    try:
        clean, _, _, _ = _repo_run(clean_stores, tmp_path / "clean-loop", generation=1)
        clean_steps = [kind for _, kind, _ in clean_stores.steps()]
    finally:
        clean_stores.close()

    with pytest.raises(_WorkerDiedError):
        _repo_run(stores, tmp_path / "loop", generation=1, die_at=1)
    committed = len(stores.steps())
    stores.new_generation()
    resumed, _, _, _ = _repo_run(stores, tmp_path / "loop", generation=2)

    # A tree id is the hash of its content, so the two databases give the same ids.
    assert resumed.best_candidate == clean.best_candidate
    assert resumed.best_score == clean.best_score
    assert resumed.metadata["candidate_tree"] == clean.metadata["candidate_tree"]
    assert len(resumed.metadata["candidate_tree"]) > 2
    steps = stores.steps()
    assert [kind for _, kind, _ in steps] == clean_steps
    assert [generation for _, _, generation in steps] == [1] * committed + [2] * (len(steps) - committed)


def test_a_harness_step_that_changes_a_path_outside_the_editable_paths_gives_no_version_on_a_real_loop(
    stores: _Stores, tmp_path: Path
) -> None:
    """The proposer compares the tree entries of the parent and the new tree, so a change outside the rules is refused.

    Args:
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    run = stores.user.workspace().start_run(
        _RUN_ID,
        step_log=stores.step_log,
        execution_generation=1,
        budget_generation=stores.budget_generation,
        grant_list_id="grants-1",
        chunk_cents=10,
        lease_slices=4,
    )
    counter = {"open": 0, "opened": 0}
    loop = EngineLoop(
        run,
        engine=stores.engine,
        trees=stores.trees,
        candidates=_CountingSource(counter),
        metrics=_CountingSource(counter),
        model=_no_model,
        model_max_cents=2,
        run_dir=tmp_path / "loop",
    )
    seed_tree = loop.put_files({"answer.txt": b"a\n", "notes.txt": b"n\n"})

    def harness(ctx: Any, task: str, tree_id: str, **_: Any) -> str:
        """Edit the allowed file and a file outside the editable paths.

        Args:
            ctx: Not used.
            task: Not used.
            tree_id: The parent tree.
            **_: The step's session, not used.

        Returns:
            The edited tree.
        """
        return loop.run(tree_id, "printf x >> answer.txt && rm notes.txt")[1]

    ctx = loop.context(repo_seed=RepoSeed(seed_tree, editable_paths=("answer.txt",)), proposer=harness)
    proposer = gepa_mod._HarnessProposer.bind(ctx, Task(""))
    assert proposer is not None

    assert proposer({"c": seed_tree}, {"c": []}, ["c"]) == {}
    assert proposer.failure is None


@pytest.mark.parametrize(
    ("command", "gives_version"),
    [
        ("chmod +x notes.txt", False),
        ("rm answer.txt && ln -s notes.txt answer.txt", False),
        ("ln -s answer.txt link.txt", False),
        ("chmod +x answer.txt", True),
    ],
    ids=["mode-only-outside", "symlink-at-an-editable-path", "new-symlink", "mode-only-inside"],
)
def test_a_harness_step_is_checked_by_its_full_tree_entries_on_a_real_loop(
    command: str, gives_version: bool, stores: _Stores, tmp_path: Path
) -> None:
    """A mode change is a change, and a step may not leave a symlink, even at a path that it may edit.

    Args:
        command: The harness step's command.
        gives_version: Whether the step gives a version.
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    loop = _plain_loop(stores, tmp_path / "loop")
    seed_tree = loop.put_files({"answer.txt": b"a\n", "notes.txt": b"n\n"})
    ctx = loop.context(
        repo_seed=RepoSeed(seed_tree, editable_paths=("answer.txt", "link.txt")),
        proposer=lambda ctx, task, tree, **_: loop.run(tree, command)[1],
    )
    proposer = _bind(ctx)

    new = proposer({"c": seed_tree}, {"c": []}, ["c"])

    assert proposer.failure is None
    assert bool(new) is gives_version


@pytest.mark.parametrize(
    ("edit", "gives_version"),
    [
        ({"src/rules.toml": ("symlink", "../answer.txt")}, False),
        ({"src/a.py": ("symlink", "rules.toml")}, False),
        ({"src/rules.toml": ("exec", "r\n")}, False),
        ({"src/a.py": ("exec", "a\n")}, True),
    ],
    ids=["symlink-at-a-refused-path", "symlink-at-an-editable-path", "mode-only-refused", "mode-only-editable"],
)
def test_the_entry_check_refuses_links_and_counts_mode_changes(
    edit: dict[str, Any], gives_version: bool, tmp_path: Path
) -> None:
    """The proposer reads ``(mode, object_id)`` of each entry itself, not only the file ids, nor only ``ctx.propose``.

    Args:
        edit: The step's edit, with ``(mode, text)`` entries.
        gives_version: Whether the step gives a version.
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees([edit])
    proposer = _bind(fake.ctx(tmp_path))
    new_tree = fake.propose("", fake.seed)

    changed, refusal = proposer.changed(fake.seed, new_tree)

    assert changed == sorted(edit)
    assert (refusal is None) is gives_version


class _FakeTrees:
    """The loop's calls for the proposer over trees held in memory, with a scripted harness step.

    A tree id is the content of the tree, so a step that changes nothing gives the parent's id, as on the loop. An
    entry is a file's text, or a ``(mode, text)`` pair for an entry of another mode, such as a symlink.
    """

    def __init__(self, edits: list[Any] | None = None) -> None:
        """Set the harness step's edits in order.

        Args:
            edits: Each step's edit: a mapping from path to new text, or ``None`` to remove the path; or an
                exception to raise. With no edits, each step adds an ``x`` to ``answer.txt`` or ``candidate.txt``.
        """
        self.edits = edits
        self.trees: dict[str, dict[str, Any]] = {}
        self.tasks: list[str] = []
        self.bases: list[str] = []
        self.seed = self.add({"answer.txt": "a\n", "src/a.py": "a\n", "src/rules.toml": "r\n"})

    def add(self, files: dict[str, Any]) -> str:
        """Store a tree, and give a stored tree with the same files its old id.

        Args:
            files: The entry by path.

        Returns:
            The tree id.
        """
        for tree_id, held in self.trees.items():
            if held == files:
                return tree_id
        tree_id = f"tree-{len(self.trees)}"
        self.trees[tree_id] = dict(files)
        return tree_id

    def propose(self, task: str, tree_id: str) -> str:
        """Run one scripted harness step over a tree.

        Args:
            task: The task text of the step.
            tree_id: The parent tree.

        Returns:
            The edited tree.

        Raises:
            Exception: The scripted exception.
        """
        self.tasks.append(task)
        self.bases.append(tree_id)
        files = dict(self.trees[tree_id])
        if self.edits is None:
            edit: Any = {path: files[path] + "x" for path in ("answer.txt",) if path in files}
        else:
            edit = self.edits.pop(0)
        if isinstance(edit, Exception):
            raise edit
        for path, text in edit.items():
            if text is None:
                files.pop(path, None)
            else:
                files[path] = text
        return self.add(files)

    def put(self, files: dict[str, bytes], base_tree_id: str | None) -> str:
        """Write files over a base tree, or into an empty tree.

        Args:
            files: The file bytes by path.
            base_tree_id: The base tree, or ``None`` for an empty tree.

        Returns:
            The new tree id.
        """
        held = dict(self.trees[base_tree_id]) if base_tree_id is not None else {}
        return self.add({**held, **{path: data.decode() for path, data in files.items()}})

    def read(self, tree_id: str, path: str) -> bytes | None:
        """Read one file.

        Args:
            tree_id: The tree.
            path: The path.

        Returns:
            The file, or ``None`` when the tree has no such file.
        """
        entry = self.trees[tree_id].get(path)
        if isinstance(entry, tuple):
            entry = entry[1]
        return None if entry is None else entry.encode()

    def list_files(self, tree_id: str, path: str = "") -> list[str] | None:
        """List the files of a tree.

        Args:
            tree_id: The tree.
            path: Not used.

        Returns:
            The sorted paths.

        Raises:
            LookupError: For a tree that is not held, as the loop does for a tree it cannot see.
        """
        if tree_id not in self.trees:
            raise LookupError(f"run cannot see tree {tree_id}")
        return sorted(self.trees[tree_id])

    def tree_entries(self, tree_id: str) -> dict[str, tuple[str, str]]:
        """Map each entry of a tree to its mode and content.

        Args:
            tree_id: The tree.

        Returns:
            ``(mode, text)`` of each entry; the text stands for its object id.
        """
        return {
            path: entry if isinstance(entry, tuple) else ("file", entry) for path, entry in self.trees[tree_id].items()
        }

    def ctx(self, tmp_path: Path, **overrides: Any) -> Any:
        """Build an engine context over these calls and a repository seed with each kind of path rule.

        Args:
            tmp_path: The run folder.
            **overrides: Other context fields.

        Returns:
            The context.
        """
        seed = RepoSeed(
            self.seed,
            editable_paths=("answer.txt", "src"),
            readonly_paths=("src/vendor",),
            constrained_paths=("src/rules.toml",),
            hidden_hashes=hidden_hashes(["eval/metric.py", "secret"]),
        )
        fields: dict[str, Any] = {
            "proposer": lambda ctx, task, tree_id, **_: self.propose(task, tree_id),
            "put_files": self.put,
            "read_file": self.read,
            "list_files": self.list_files,
            "tree_entries": self.tree_entries,
            "repo_seed": seed,
        }
        return make_ctx(str(tmp_path), **{**fields, **overrides})


def _bind(ctx: Any, task: Task | None = None) -> Any:
    """Bind a proposer to a context, and fail the test when the context gives none.

    Args:
        ctx: The engine context.
        task: The task; an empty one by default.

    Returns:
        The proposer.
    """
    proposer = gepa_mod._HarnessProposer.bind(ctx, task or Task(""))
    assert proposer is not None
    return proposer


def test_a_harness_step_that_edits_an_editable_file_gives_its_tree(tmp_path: Path) -> None:
    """The harness edits the parent tree, and its tree is the new version.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees([{"answer.txt": "b\n", "src/new.py": "n\n"}])
    proposer = _bind(fake.ctx(tmp_path))

    new = proposer({"c": fake.seed}, {"c": []}, ["c"])

    assert new == {"c": "tree-1"}
    assert fake.trees["tree-1"]["answer.txt"] == "b\n"
    assert fake.bases == [fake.seed]


def test_a_harness_step_that_changes_nothing_gives_no_version(tmp_path: Path) -> None:
    """A step that gives the parent's tree is no new version, so GEPA scores no copy of the parent.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees([{}, {"answer.txt": "a\n"}])
    proposer = _bind(fake.ctx(tmp_path))

    assert proposer({"c": fake.seed}, {"c": []}, ["c"]) == {}
    assert proposer({"c": fake.seed}, {"c": []}, ["c"]) == {}
    assert proposer.failure is None


def test_a_run_whose_steps_change_nothing_scores_only_the_parent(tmp_path: Path) -> None:
    """Each proposal that changes nothing is skipped, so the server scores only the seed.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees([{}] * 40)
    scored: list[Any] = []

    def score(candidate: Any, case: Any) -> tuple[float, dict[str, Any]]:
        """Record each score call.

        Args:
            candidate: The version.
            case: The case.

        Returns:
            A constant score and no side information.
        """
        scored.append(candidate)
        return 1.0, {}

    GepaEngine().run(Task("", cases=list(_CASES)), EvalServer(score, max_evals=14), fake.ctx(tmp_path))

    assert fake.tasks
    assert set(scored) == {fake.seed}


@pytest.mark.parametrize(
    ("editable", "edit"),
    [
        (("answer.txt", "src"), {"README.md": "x"}),
        (("answer.txt", "src"), {"secret/key.txt": "x"}),
        (("answer.txt", "src"), {"src/rules.toml": "x"}),
        (("answer.txt", "src"), {"src/rules.toml": None}),
        (("answer.txt", "src"), {"src/vendor/lib.py": "x"}),
        (("answer.txt", "src"), {"answer.txt": "b\n", "README.md": "x"}),
        ((".",), {"eval/metric.py": "x"}),
        ((".",), {".optimize/exploits/a.py": "x"}),
        ((".",), {".OPTIMIZE": "x"}),
        ((".",), {".GIT/config": "x"}),
        ((".",), {"src/.Git/HEAD": "x"}),
        (("answer.txt", "src"), {"__pycache__/sitecustomize.py": "x"}),
        (("answer.txt", "src"), {"__pycache__/sub/a.pyc": "x"}),
        (("answer.txt", "src"), {"x.pyc": "x"}),
    ],
)
def test_a_harness_step_that_breaks_a_path_rule_gives_no_version(
    editable: tuple[str, ...], edit: dict[str, str | None], tmp_path: Path
) -> None:
    """Each added, changed or removed path must keep the path rules, else the step gives no version.

    Args:
        editable: The seed's editable paths.
        edit: The step's edit.
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees([edit])
    seed = RepoSeed(
        fake.seed,
        editable_paths=editable,
        readonly_paths=("src/vendor",),
        constrained_paths=("src/rules.toml",),
        hidden_hashes=hidden_hashes(["eval/metric.py", "secret"]),
    )
    proposer = _bind(fake.ctx(tmp_path, repo_seed=seed))

    assert proposer({"c": fake.seed}, {"c": []}, ["c"]) == {}
    assert proposer.failure is None


def test_a_harness_step_that_runs_a_python_entry_module_keeps_its_version(tmp_path: Path) -> None:
    """Bytecode that importing a module writes into ``__pycache__`` breaks no path rule (SKY-1251).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees(
        [
            {"answer.txt": "b\n", "__pycache__/run.cpython-312.pyc": "x", "eval/__pycache__/m.cpython-312.pyc": "x"},
            {"__pycache__/run.cpython-312.pyc": "y"},
        ]
    )
    proposer = _bind(fake.ctx(tmp_path))

    assert proposer({"c": fake.seed}, {"c": []}, ["c"]) == {"c": "tree-1"}
    assert proposer({"c": fake.seed}, {"c": []}, ["c"]) == {}
    assert proposer.failure is None


def test_a_harness_step_may_change_a_path_that_only_starts_like_the_exploits_folder(tmp_path: Path) -> None:
    """``.optimizer`` and ``.optimize/exploits2`` are neither the exploits folder nor one of its parents.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees([{".optimizer": "x", ".optimize/exploits2/a.py": "x"}])
    proposer = _bind(fake.ctx(tmp_path, repo_seed=RepoSeed(fake.seed, editable_paths=(".",))))

    assert proposer({"c": fake.seed}, {"c": []}, ["c"]) == {"c": "tree-1"}


def test_the_brief_names_no_hidden_protected_or_read_only_path(tmp_path: Path) -> None:
    """The brief lists the visible editable, protected and read-only paths, and leaves out the hidden ones.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees([{}])
    seed = RepoSeed(
        fake.seed,
        editable_paths=("answer.txt", "eval/cases"),
        constrained_paths=("ascent.toml", "src/rules.toml"),
        readonly_paths=("eval/data", "vendor"),
        hidden_hashes=hidden_hashes(["ascent.toml", "eval"]),
    )
    proposer = _bind(fake.ctx(tmp_path, repo_seed=seed), Task("", objective="Make it long.", background="Short."))

    proposer({"c": fake.seed}, {"c": [{"Feedback": "too short"}]}, ["c"])

    brief = fake.tasks[0]
    assert "Goal: Make it long." in brief
    assert "Background:\nShort." in brief
    assert "too short" in brief
    assert "You may change: `answer.txt`. Leave everything else as it is." in brief
    assert "The repository rules protect: src/rules.toml." in brief
    assert "Submodules and Git LFS files stay as fetched: vendor." in brief
    assert "ascent.toml" not in brief
    assert "eval/" not in brief


def test_a_hidden_path_outside_the_editable_paths_gets_the_answer_of_any_other_path(tmp_path: Path) -> None:
    """A hidden and a plain name outside the editable paths get the same answer, so it does not show which is hidden.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    proposer = _bind(_FakeTrees().ctx(tmp_path))

    for hidden, plain in (("secret", "public"), ("secret/key.txt", "public/key.txt"), ("eval/metric.py", "docs/a.py")):
        assert proposer.hidden(hidden)
        assert not proposer.hidden(plain)
        hidden_note, plain_note = proposer.path_problem(hidden), proposer.path_problem(plain)
        assert hidden_note is not None
        assert plain_note is not None
        assert hidden_note.replace(hidden, "<path>") == plain_note.replace(plain, "<path>")


@pytest.mark.parametrize("error", [LoopStoppedError("Run run-1 is closed."), TypeError("a bug"), KeyError("x")])
def test_an_error_in_a_harness_step_ends_the_run_and_is_not_retried(error: Exception, tmp_path: Path) -> None:
    """GEPA logs a proposer's error and retries it, so the proposer keeps the error and the engine raises it.

    Args:
        error: The error of the step.
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees([error])
    proposer = _bind(fake.ctx(tmp_path))
    with pytest.raises(type(error)):
        proposer({"c": fake.seed}, {"c": []}, ["c"])
    assert proposer.failure is error
    with pytest.raises(type(error)) as again:
        proposer({"c": fake.seed}, {"c": []}, ["c"])
    assert again.value is error
    assert len(fake.tasks) == 1

    fake = _FakeTrees([error])
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=40)
    with pytest.raises(type(error)):
        GepaEngine().run(Task("", cases=list(_CASES)), server, fake.ctx(tmp_path))
    assert len(fake.tasks) == 1
    assert server.used < 40


def test_a_component_that_the_parent_lacks_is_kept_as_the_failure(tmp_path: Path) -> None:
    """GEPA would retry a proposal for a component that the parent lacks, so the ``KeyError`` ends the run.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees()
    proposer = _bind(fake.ctx(tmp_path))
    with pytest.raises(KeyError):
        proposer({"c": fake.seed}, {}, ["other"])
    assert isinstance(proposer.failure, KeyError)
    assert fake.tasks == []


def test_the_reflection_cost_cap_reads_the_lane_harness_cost(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """GEPA keeps its reflection cost cap on the loop, and its cost stopper reads this lane's harness steps.

    An Auto lane gets a share of the proposer budget, so the lane must stop at that share (SKY-1093).

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Pytest's temporary folder.
    """
    configs: list[Any] = []

    def exhausted(**kwargs: Any) -> None:
        """Record GEPA's config, then stop as the scorer cap does before GEPA saves a state.

        Args:
            **kwargs: GEPA's arguments.

        Raises:
            BudgetExhaustedError: Always.
        """
        configs.append(kwargs["config"])
        raise BudgetExhaustedError

    class Harness:
        """Harness proposer fake that records each step's session label and costs by label."""

        def __init__(self, fake: _FakeTrees) -> None:
            """Keep the fake tree store.

            Args:
                fake: The fake tree store that runs each step.
            """
            self.fake = fake
            self.sessions: list[str | None] = []

        def __call__(self, ctx: Any, task: str, tree_id: str, *, session: str | None = None) -> str:
            """Run one step and record its label.

            Args:
                ctx: Not used.
                task: The task text of the step.
                tree_id: The parent tree.
                session: The step's label.

            Returns:
                The edited tree.
            """
            self.sessions.append(session)
            return self.fake.propose(task, tree_id)

        def cost_usd(self, session: str | None = None) -> float:
            """Return a cost only for this lane's label, so a sum over every step would show.

            Args:
                session: The label to sum.

            Returns:
                0.25 for this lane's label, else 9.0.
            """
            return 0.25 if session == f"gepa:{tmp_path.name}" else 9.0

    monkeypatch.setattr(gepa_mod, "optimize_anything", exhausted)
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=4)
    fake = _FakeTrees()
    harness = Harness(fake)
    ctx = fake.ctx(tmp_path, proposer=harness, proposer_token_budget_usd=0.1)
    GepaEngine().run(Task("", cases=list(_CASES)), server, ctx)
    GepaEngine().run(Task("a", cases=list(_CASES)), server, make_ctx(str(tmp_path), proposer_token_budget_usd=0.1))

    assert configs[0].engine.max_reflection_cost == 0.1
    proposer = configs[0].reflection.custom_candidate_proposer
    assert isinstance(proposer, gepa_mod._HarnessProposer)
    assert proposer.total_cost == 0.25
    proposer({"c": fake.seed}, {"c": []}, ["c"])
    assert harness.sessions == [f"gepa:{tmp_path.name}"]
    assert configs[1].engine.max_reflection_cost == 0.1
    assert configs[1].reflection.custom_candidate_proposer is None


def test_a_repository_run_with_no_loop_is_refused(tmp_path: Path) -> None:
    """A repository run with no harness step, no loop calls or no seed fails closed (SKY-728).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=4)
    fake = _FakeTrees()
    no_propose = fake.ctx(tmp_path, native_options=_OPTIONS, proposer=None)
    no_calls = fake.ctx(tmp_path, native_options=_OPTIONS, tree_entries=None)
    no_seed = fake.ctx(tmp_path, native_options=_OPTIONS, repo_seed=None)
    no_loop = make_ctx(str(tmp_path), native_options=_OPTIONS)

    for ctx in (no_propose, no_calls, no_seed, no_loop):
        with pytest.raises(ServiceError, match="only on the worker engine loop"):
            GepaEngine().run(Task(""), server, ctx)
    assert fake.tasks == []


@pytest.mark.parametrize(
    ("proposer", "setting"),
    [
        (BlackboxProposer(install_command="pip install agent"), "install_command"),
        (BlackboxProposer(harness="codex", run_command="my-agent"), "run_command"),
    ],
)
def test_a_stored_run_with_an_unsupported_proposer_setting_fails_before_the_seed_is_scored(
    proposer: BlackboxProposer, setting: str, tmp_path: Path
) -> None:
    """A stored repository run with a setting that the harness step drops fails at start and names the setting.

    Args:
        proposer: The run's proposer settings.
        setting: The setting that the refusal names.
        tmp_path: Pytest's temporary folder.
    """
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=4)
    fake = _FakeTrees()
    options = dataclasses.replace(_OPTIONS, proposer=proposer)

    with pytest.raises(ServiceError, match=setting):
        GepaEngine().run(Task("", cases=list(_CASES)), server, fake.ctx(tmp_path, native_options=options))
    assert server.used == 0
    assert fake.tasks == []


def test_a_repository_run_with_no_evals_left_returns_the_seed_tree(tmp_path: Path) -> None:
    """On the loop a version is a tree id, so a run with no task seed and no scorer calls left returns the seed tree.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees()
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=0)

    result = GepaEngine().run(Task("", cases=list(_CASES)), server, fake.ctx(tmp_path))

    assert result.best_candidate == fake.seed


def test_a_repository_run_that_gepa_ends_with_no_result_returns_the_seed_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When GEPA stops with no saved state, a loop run with no task seed returns the run's seed tree.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Pytest's temporary folder.
    """

    def exhausted(**kwargs: Any) -> None:
        """Stop as the scorer cap does before GEPA saves a state.

        Args:
            **kwargs: Not used.

        Raises:
            BudgetExhaustedError: Always.
        """
        raise BudgetExhaustedError

    monkeypatch.setattr(gepa_mod, "optimize_anything", exhausted)
    fake = _FakeTrees()
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=4)

    result = GepaEngine().run(Task("", cases=list(_CASES)), server, fake.ctx(tmp_path))

    assert result.best_candidate == fake.seed


def test_a_repository_run_starts_from_the_task_seed_when_it_is_a_tree_of_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Auto's continuation gives the winner's tree as the task seed, so GEPA starts and falls back there.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Pytest's temporary folder.
    """
    seeds: list[Any] = []

    def exhausted(**kwargs: Any) -> None:
        """Record GEPA's seed, then stop as the scorer cap does before GEPA saves a state.

        Args:
            **kwargs: GEPA's arguments.

        Raises:
            BudgetExhaustedError: Always.
        """
        seeds.append(kwargs["seed_candidate"])
        raise BudgetExhaustedError

    monkeypatch.setattr(gepa_mod, "optimize_anything", exhausted)
    fake = _FakeTrees()
    winner = fake.add({"answer.txt": "axx\n"})
    task = Task(winner, cases=list(_CASES))
    no_evals = EvalServer(lambda candidate, case: (1.0, {}), max_evals=0)
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=4)

    assert GepaEngine().run(task, no_evals, fake.ctx(tmp_path)).best_candidate == winner
    assert GepaEngine().run(task, server, fake.ctx(tmp_path)).best_candidate == winner
    assert seeds == [winner]


def test_the_start_tree_is_the_task_seed_only_when_the_real_loop_can_see_it(stores: _Stores, tmp_path: Path) -> None:
    """On a real loop, a tree id of the run is the start, empty and ``None`` give the seed tree, and text fails.

    Args:
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    run = stores.user.workspace().start_run(
        _RUN_ID,
        step_log=stores.step_log,
        execution_generation=1,
        budget_generation=stores.budget_generation,
        grant_list_id="grants-1",
        chunk_cents=10,
        lease_slices=4,
    )
    counter = {"open": 0, "opened": 0}
    loop = EngineLoop(
        run,
        engine=stores.engine,
        trees=stores.trees,
        candidates=_CountingSource(counter),
        metrics=_CountingSource(counter),
        model=_no_model,
        model_max_cents=2,
        run_dir=tmp_path / "loop",
    )
    seed_tree = loop.put_files({"answer.txt": b"a\n"})
    winner = loop.put_files({"answer.txt": b"axx\n"})
    ctx = loop.context(
        repo_seed=RepoSeed(seed_tree, editable_paths=("answer.txt",)), proposer=lambda ctx, task, tree, **_: tree
    )

    def start(seed: str | None) -> str:
        """Return the start tree for one task seed.

        Args:
            seed: The task's seed.

        Returns:
            The start tree.
        """
        return _bind(ctx, Task(seed)).start()

    assert start(winner) == winner
    # A silent fallback would optimize the run's seed in place of the version that the caller gave.
    with pytest.raises(ServiceError, match="not a version of this run"):
        start("text seed")
    with pytest.raises(ServiceError, match="not a version of this run"):
        start("0" * 64)
    assert start("") == seed_tree
    assert start(None) == seed_tree
    assert counter["opened"] == 0


@pytest.mark.parametrize("error", [KeyError("entry"), IndexError("list index out of range")])
def test_a_lookup_bug_in_the_start_check_ends_the_run(error: LookupError, tmp_path: Path) -> None:
    """A ``KeyError`` or an ``IndexError`` from a loop read is a bug, so it does not read as an unseen tree.

    Args:
        error: The error that the bug raises.
        tmp_path: Pytest's temporary folder.
    """

    def broken(tree_id: str, path: str = "") -> list[str]:
        """Fail as a bug does.

        Args:
            tree_id: Not used.
            path: Not used.

        Raises:
            LookupError: Always, the parametrized error.
        """
        raise error

    proposer = _bind(_FakeTrees().ctx(tmp_path, list_files=broken), Task("tree-winner"))
    with pytest.raises(type(error)):
        proposer.start()


def test_the_eval_server_budget_stop_reaches_the_engine_budget_path_on_the_loop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only the eval server raises ``BudgetExhaustedError``, so the proposer keeps no failure and the run has a version.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees()
    server = EvalServer(lambda candidate, case: (float(len(str(candidate))), {}), max_evals=40)
    evaluate = server.evaluate
    scored: list[Any] = []

    def capped(candidate: Any, example: Any = None) -> tuple[float | None, dict[str, Any]]:
        """Score as the server does, and stop as its cap does after ten scores.

        Args:
            candidate: The version.
            example: The case.

        Returns:
            The server's score and side information.

        Raises:
            BudgetExhaustedError: After ten scores.
        """
        if len(scored) == 10:
            raise BudgetExhaustedError("scorer-run budget of 10 exhausted")
        scored.append(candidate)
        return evaluate(candidate, example)

    monkeypatch.setattr(server, "evaluate", capped)

    result = GepaEngine().run(Task("", cases=list(_CASES)), server, fake.ctx(tmp_path))

    assert len(scored) == 10
    assert fake.tasks
    assert result.best_candidate in fake.trees


def _plain_loop(stores: _Stores, run_dir: Path) -> EngineLoop:
    """Build an engine loop over local boxes that makes no model call.

    Args:
        stores: The run's stores.
        run_dir: The loop's local folder.

    Returns:
        The loop.
    """
    run = stores.user.workspace().start_run(
        _RUN_ID,
        step_log=stores.step_log,
        execution_generation=1,
        budget_generation=stores.budget_generation,
        grant_list_id="grants-1",
        chunk_cents=10,
        lease_slices=4,
    )
    counter = {"open": 0, "opened": 0}
    return EngineLoop(
        run,
        engine=stores.engine,
        trees=stores.trees,
        candidates=_CountingSource(counter),
        metrics=_CountingSource(counter),
        model=_no_model,
        model_max_cents=2,
        run_dir=run_dir,
    )


_SEED_PATCH_TEXT = "diff --git a/answer.txt b/answer.txt\n--- a/answer.txt\n+++ b/answer.txt\n@@ -1 +1 @@\n-a\n+b\n"


@pytest.mark.parametrize(
    "patch",
    [_SEED_PATCH_TEXT, "--- a/answer.txt\n+++ b/answer.txt\n@@ -1 +1 @@\n-a\n+b\n"],
    ids=["git-diff", "plain-diff"],
)
def test_a_seed_patch_becomes_the_start_tree_on_a_real_loop(patch: str, stores: _Stores, tmp_path: Path) -> None:
    """A continuous check or the user gives a patch as the seed, so GEPA applies it to the run's seed tree.

    Args:
        patch: The seed patch.
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    loop = _plain_loop(stores, tmp_path / "loop")
    seed_tree = loop.put_files({"answer.txt": b"a\n", "notes.txt": b"n\n"})
    seed = RepoSeed(seed_tree, editable_paths=("answer.txt",))
    ctx = loop.context(native_options=_OPTIONS, repo_seed=seed, proposer=lambda ctx, task, tree, **_: tree)

    start = _bind(ctx, Task(patch)).start()

    assert loop.read_file(start, "answer.txt") == b"b\n"
    assert loop.read_file(start, "notes.txt") == b"n\n"
    assert loop.read_file(start, gepa_mod._SEED_PATCH) is None
    # A run with no scorer calls left gives back the version it starts from: the patched tree, not the patch.
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=0)
    assert GepaEngine().run(Task(patch, cases=list(_CASES)), server, ctx).best_candidate == start


# Replaces the editable ``answer.txt`` with a symlink to the protected ``notes.txt``.
_SYMLINK_PATCH = (
    "diff --git a/answer.txt b/answer.txt\ndeleted file mode 100644\n--- a/answer.txt\n+++ /dev/null\n"
    "@@ -1 +0,0 @@\n-a\n"
    "diff --git a/answer.txt b/answer.txt\nnew file mode 120000\n--- /dev/null\n+++ b/answer.txt\n"
    "@@ -0,0 +1 @@\n+notes.txt\n\\ No newline at end of file\n"
)


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        (_SEED_PATCH_TEXT.replace("-a\n", "-z\n"), "does not apply"),
        (_SEED_PATCH_TEXT.replace("answer.txt", "notes.txt").replace("-a\n", "-n\n"), "may not change"),
        ("diff --git a/notes.txt b/notes.txt\nold mode 100644\nnew mode 100755\n", "may not change"),
        (_SYMLINK_PATCH, "may not change"),
    ],
    ids=["does-not-apply", "outside-the-editable-paths", "mode-only-outside-the-editable-paths", "symlink"],
)
def test_a_seed_patch_that_fails_or_breaks_a_path_rule_ends_the_run(
    patch: str, message: str, stores: _Stores, tmp_path: Path
) -> None:
    """A seed patch that git refuses, or that changes a protected path, fails closed and is not optimized.

    Args:
        patch: The seed patch.
        message: A part of the expected error.
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    loop = _plain_loop(stores, tmp_path / "loop")
    seed_tree = loop.put_files({"answer.txt": b"a\n", "notes.txt": b"n\n"})
    ctx = loop.context(
        repo_seed=RepoSeed(seed_tree, editable_paths=("answer.txt",)), proposer=lambda ctx, task, tree, **_: tree
    )

    with pytest.raises(ServiceError, match=message):
        _bind(ctx, Task(patch)).start()


def test_a_harness_step_slower_than_a_model_client_timeout_runs_in_the_engine_thread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """GEPA calls the proposer in its own thread, so no HTTP model client and no client timeout wraps a step.

    A step can take up to 30 minutes, more than LiteLLM's 600 second default, so the test makes LiteLLM's
    timeout shorter than the step and refuses the local reflection endpoint. The run must still finish.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Pytest's temporary folder.
    """
    fake = _FakeTrees()
    threads: list[threading.Thread] = []

    def slow(ctx: Any, task: str, tree_id: str, **_: Any) -> str:
        """Run a step that outlasts the model client's timeout.

        Args:
            ctx: Not used.
            task: The task text.
            tree_id: The parent tree.
            **_: The step's session, not used.

        Returns:
            The edited tree.
        """
        threads.append(threading.current_thread())
        time.sleep(0.2)
        return fake.propose(task, tree_id)

    def no_endpoint(ctx: Any) -> Any:
        """Fail the test: a harness step must not go through the local reflection endpoint.

        Args:
            ctx: Not used.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("GEPA opened the reflection endpoint")

    monkeypatch.setattr(litellm, "request_timeout", 0.01)
    monkeypatch.setattr(upstream_mod, "reflection_endpoint", no_endpoint)
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=14)

    result = GepaEngine().run(Task("", cases=list(_CASES)), server, fake.ctx(tmp_path, proposer=slow))

    assert threads
    assert set(threads) == {threading.current_thread()}
    assert result.best_candidate in fake.trees
