"""Tests for the built-in optimizer programs on the SDK, with a fake model and a fake scorer (SKY-1295).

The repository tests run a program on a real engine loop over a SQLite file, the local-filesystem object store and
local subprocess boxes. No test uses the network or makes a paid call.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.billing.budgets import BudgetService
from core.billing.signals import BudgetReached
from core.exceptions import ServiceError
from core.storage.models import AgentStepModel, Base, BillingCustomerModel, JobModel
from core.storage.object_store import LocalObjectStore
from core.storage.step_log_store import StepLogStore
from core.storage.tree_store import TreeEntry, TreeStore
from core.storage.workspace_store import WorkspaceStore
from core.worker.actors import User
from core.worker.engine_loop import ROOT_AGENT_ID, EngineLoop

from ..feedback import PROGRESS_CANDIDATE
from ..harness import GatewayConfig
from ..native_runtime import NativeOptions
from ..programs import best_of_n, gepa
from ..protocol import EngineContext, EvalServer, ModelReply, RepoSeed, Result, Task
from ..registry import get_engine
from ..sandbox import LocalSubprocessRuntime, SandboxSpec
from ..sandbox_contract import SandboxSession
from ..sdk_runner import ProgramEngine
from ..tree_sandbox import RuntimeBoxSource


def _server(max_evals: int, direction: str = "maximize") -> EvalServer:
    """Score a text version by how many ``x`` it holds, plus the case.

    Args:
        max_evals: The scorer-run cap.
        direction: ``maximize`` or ``minimize``.

    Returns:
        The server.
    """

    def score(candidate: Any, case: Any) -> tuple[float, dict[str, Any]]:
        """Count the ``x`` characters.

        Args:
            candidate: The text.
            case: The case number, or ``None``.

        Returns:
            The score and the feedback.
        """
        count = str(candidate).count("x")
        return float(count if direction == "maximize" else 10 - count) + (case or 0), {"feedback": f"{count} x"}

    return EvalServer(score, max_evals=max_evals, direction=direction)


class _Model:
    """A fake Proposer model: it adds one ``x`` to the current candidate."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.prompts: list[str] = []

    def __call__(self, prompt: Any) -> str:
        """Answer with the current candidate plus one ``x``.

        Args:
            prompt: The brief, as text or chat messages.

        Returns:
            The reply.
        """
        text = prompt if isinstance(prompt, str) else prompt[0]["content"]
        self.prompts.append(text)
        current = re.search(r"## Current candidate\n```\n(.*?)\n```", text, re.DOTALL)
        assert current is not None
        return f"```\n{current.group(1)}x\n```"


def _context(model: _Model, run_dir: Path, **fields: Any) -> EngineContext:
    """Return a text run's context.

    Args:
        model: The fake model.
        run_dir: The run folder.
        **fields: More context fields.

    Returns:
        The context.
    """
    return EngineContext(reflection_lm=model, run_dir=str(run_dir), **fields)


def _settings(task: Task, ctx: EngineContext) -> dict[str, Any]:
    """Give the programs the run folder and the seed, as the registry does.

    Args:
        task: Not used.
        ctx: The run's context.

    Returns:
        The program's extra input keys.
    """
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
    # With no validation split GEPA ranks versions on the train cases.
    assert result.metadata["selection_scope"] == "training"
    assert result.total_evals <= 30
    assert (tmp_path / "gepa" / "gepa_state.bin").exists()


def test_gepa_with_no_budget_names_no_version(tmp_path: Path) -> None:
    """Return the baseline with no score when the budget is spent before GEPA starts."""
    engine = ProgramEngine("gepa", gepa.optimize, settings=_settings)
    result = engine.run(Task(seed_candidate="a", cases=[0]), _server(0), _context(_Model(), tmp_path))
    assert (result.best_candidate, result.best_score) == ("a", None)


class _CostlyModel(_Model):
    """A fake model that costs one dollar for each call, as a metered model reports it."""

    @property
    def total_cost(self) -> float:
        """Return the spend so far.

        Returns:
            One dollar for each call.
        """
        return float(len(self.prompts))


def test_gepa_stops_a_text_run_at_the_proposer_cost_limit(tmp_path: Path) -> None:
    """A text run reports the model's spend, so GEPA's reflection cost stopper ends the run (SKY-1093).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    model = _CostlyModel()
    engine = ProgramEngine(
        "gepa", gepa.optimize, settings=lambda task, ctx: {**_settings(task, ctx), "proposer_budget_usd": 0.5}
    )
    ctx = _context(model, tmp_path, proposer_token_budget_usd=0.5)
    engine.run(Task(seed_candidate="a", cases=[0, 1]), _server(40), ctx)
    assert len(model.prompts) == 1


def test_gepa_with_a_validation_split_announces_versions_and_keeps_its_best_at_a_budget_stop(tmp_path: Path) -> None:
    """GEPA scores train cases in minibatches, so a version is announced when the validation split scores it.

    When the spending budget stops the run, GEPA's state names the best version so far.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    events: list[str] = []
    checks = {"count": 0}

    def check_budget() -> None:
        """Stop the run after some paid steps.

        Raises:
            BudgetReached: At the 60th check.
        """
        checks["count"] += 1
        if checks["count"] >= 60:
            raise BudgetReached

    model = _Model()
    ctx = _context(
        model,
        tmp_path,
        check_budget=check_budget,
        progress_callback=lambda kind, _payload: events.append(kind),
    )
    engine = ProgramEngine("gepa", gepa.optimize, settings=_settings)
    task = Task(seed_candidate="a", cases=list(range(8)), valset=[0, 0])
    with pytest.raises(BudgetReached) as stop:
        engine.run(task, _server(200), ctx)

    assert events.count(PROGRESS_CANDIDATE) >= 2
    result = stop.value.result
    assert isinstance(result, Result)
    assert str(result.best_candidate).count("x") >= 1
    assert stop.value.evidence["selection_scope"] == "validation"


_RUN_ID = "run-1"
_BOX_SPEC = SandboxSpec(lifetime_seconds=60, allowed_hosts=(), operation_key="op")
_CASES = [{"case": 0}, {"case": 1}]
_OPTIONS = NativeOptions(
    runtime="docker",
    model="m",
    gateway=GatewayConfig(url="https://gw.example/v1", api_key="secret-key"),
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

    def tree(self, files: dict[str, str]) -> str:
        """Store files as one tree.

        Args:
            files: The file text by name.

        Returns:
            The tree id.
        """
        entries = [TreeEntry(name, "file", self.trees.put_blob(_RUN_ID, text.encode())) for name, text in files.items()]
        return self.trees.put_tree(_RUN_ID, entries)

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


class _WorkerDiedError(BaseException):
    """The worker dies in the middle of a call: like a kill, no handler of ``Exception`` sees it."""


class _CountingSource(RuntimeBoxSource):
    """Open a local box for each acquire, and count the boxes that it opens."""

    def __init__(self, counter: dict[str, int]) -> None:
        """Bind the source to a shared counter.

        Args:
            counter: Holds ``opened``.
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
        self.counter["opened"] += 1
        return super().acquire(agent_id, grants)


class _RepoHarness:
    """A fake Proposer step on a real loop: one command step that runs ``command`` in the parent tree."""

    def __init__(self, loop: EngineLoop, command: str, die_at: int | None = None) -> None:
        """Bind the harness to the loop.

        Args:
            loop: The engine loop whose command steps the harness commits.
            command: The shell command of each step.
            die_at: The index of the step after whose commit the worker dies; ``None`` never dies.
        """
        self.loop = loop
        self.command = command
        self.die_at = die_at
        self.calls = 0

    def __call__(self, ctx: Any, task: str, tree_id: str, **_: Any) -> str:
        """Edit the tree with one committed command step.

        Args:
            ctx: The engine context, not used.
            task: The brief, not used.
            tree_id: The parent tree.
            **_: The step's session, not used.

        Returns:
            The edited tree.

        Raises:
            _WorkerDiedError: After the step at ``die_at`` commits.
        """
        _result, new_tree = self.loop.run(tree_id, self.command)
        if self.calls == self.die_at:
            raise _WorkerDiedError
        self.calls += 1
        return new_tree


def _no_model(prompt: Any, tools: Any = None) -> ModelReply:
    """Fail the test: on the loop every repository edit is a Proposer step, so no model call is made.

    Args:
        prompt: Not used.
        tools: Not used.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("The program called the loop's model outside a Proposer step")


def _repo_run(
    stores: _Stores,
    run_dir: Path,
    engine: str,
    *,
    generation: int,
    die_at: int | None = None,
    command: str = "printf x >> answer.txt",
    counter: dict[str, int] | None = None,
    seed_patch: str = "",
) -> tuple[Result, dict[str, int], EngineLoop]:
    """Run a built-in program on a repository, on an engine loop over local boxes and the fake harness.

    Args:
        stores: The run's stores.
        run_dir: The loop's local folder.
        engine: The engine id.
        generation: The job's execution generation.
        die_at: The harness step after which the worker dies.
        command: The command of each harness step.
        counter: The box counter; a new one when ``None``.
        seed_patch: The task's seed: empty for the run's seed tree, or a patch.

    Returns:
        The result, the box counter and the loop.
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
    counter = {"opened": 0} if counter is None else counter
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
    metric_tree = stores.tree({"metric.txt": "len"})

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

    seed = RepoSeed(stores.tree({"answer.txt": "a\n", "notes.txt": "n\n"}), editable_paths=("answer.txt",))
    ctx = loop.context(native_options=_OPTIONS, repo_seed=seed, proposer=_RepoHarness(loop, command, die_at=die_at))
    result = get_engine(engine).run(Task(seed_patch, cases=list(_CASES)), loop.server(score, max_evals=24), ctx)
    return result, counter, loop


@pytest.mark.parametrize("engine", ["gepa", "best_of_n"])
def test_a_repository_run_edits_with_proposer_steps_and_scores_in_boxes(
    engine: str, stores: _Stores, tmp_path: Path
) -> None:
    """Run a program on a real loop: each edit is one Proposer step, and the program makes no model call.

    Args:
        engine: The engine id.
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    result, _, loop = _repo_run(stores, tmp_path / "loop", engine, generation=1)

    answer = loop.read_file(str(result.best_candidate), "answer.txt")
    assert answer is not None
    assert answer.startswith(b"a\nx")
    assert result.best_score == len(answer)
    assert "model" not in [kind for _, kind, _ in stores.steps()]


@pytest.mark.parametrize("engine", ["gepa", "best_of_n"])
def test_a_killed_program_replays_its_finished_calls_with_no_new_box(
    engine: str, stores: _Stores, tmp_path: Path
) -> None:
    """Kill the worker after the second Proposer step commits, and restart the program on the same step log.

    The finished calls replay from the step log: the restart opens only the boxes that a clean run opens after
    them (SKY-1295 acceptance). The fake Proposer is a command step, so this test counts boxes, not model calls.

    Args:
        engine: The engine id.
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    clean_stores = _Stores(tmp_path / "clean")
    try:
        clean, clean_boxes, _ = _repo_run(clean_stores, tmp_path / "clean-loop", engine, generation=1)
        clean_steps = [kind for _, kind, _ in clean_stores.steps()]
    finally:
        clean_stores.close()

    killed_boxes = {"opened": 0}
    with pytest.raises(_WorkerDiedError):
        _repo_run(stores, tmp_path / "loop", engine, generation=1, die_at=1, counter=killed_boxes)
    committed = len(stores.steps())
    stores.new_generation()
    resumed, resumed_boxes, _ = _repo_run(stores, tmp_path / "loop", engine, generation=2)

    # A tree id is the hash of its content, so the two databases give the same ids.
    assert resumed.best_candidate == clean.best_candidate
    assert resumed.best_score == clean.best_score
    steps = stores.steps()
    assert [kind for _, kind, _ in steps] == clean_steps
    assert [generation for _, _, generation in steps] == [1] * committed + [2] * (len(steps) - committed)
    # Each box of the killed run served a committed step, and the restart opens none for those steps.
    assert killed_boxes["opened"] > 0
    assert killed_boxes["opened"] + resumed_boxes["opened"] == clean_boxes["opened"]


def test_a_proposer_step_that_breaks_a_path_rule_gives_no_version(stores: _Stores, tmp_path: Path) -> None:
    """A step that removes a file outside the editable paths gives no version, so no scorer run is paid for it.

    Args:
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    result, _, loop = _repo_run(
        stores, tmp_path / "loop", "best_of_n", generation=1, command="printf x >> answer.txt && rm notes.txt"
    )

    assert loop.read_file(str(result.best_candidate), "notes.txt") == b"n\n"
    assert result.best_score is None


def test_an_edit_that_changes_only_bytecode_gives_no_version(stores: _Stores, tmp_path: Path) -> None:
    """Bytecode in a ``__pycache__`` folder is no new version, so Best-of-N stops with the baseline.

    Args:
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    command = "mkdir -p __pycache__ && printf x > __pycache__/m.cpython-313.pyc"
    result, _, _ = _repo_run(stores, tmp_path / "loop", "best_of_n", generation=1, command=command)

    assert result.best_candidate == stores.tree({"answer.txt": "a\n", "notes.txt": "n\n"})
    assert result.best_score is None


_SEED_PATCH_TEXT = "diff --git a/answer.txt b/answer.txt\n--- a/answer.txt\n+++ b/answer.txt\n@@ -1 +1 @@\n-a\n+b\n"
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
    with pytest.raises(ServiceError, match=message):
        _repo_run(stores, tmp_path / "loop", "gepa", generation=1, seed_patch=patch)


def test_a_seed_patch_inside_the_editable_paths_is_the_baseline(stores: _Stores, tmp_path: Path) -> None:
    """A seed patch that keeps the path rules gives the baseline that every version starts from.

    Args:
        stores: The stores of the run.
        tmp_path: Pytest's temporary folder.
    """
    result, _, loop = _repo_run(stores, tmp_path / "loop", "best_of_n", generation=1, seed_patch=_SEED_PATCH_TEXT)

    answer = loop.read_file(str(result.best_candidate), "answer.txt")
    assert answer is not None
    assert answer.startswith(b"b\nx")
