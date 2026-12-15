"""Tests for AutoResearch in the worker engine loop (SKY-725, SKY-1091).

The tests use the real engine loop over a SQLite file, local subprocess boxes,
a fake ``ctx.propose_in_lab`` harness step and a pure Python scorer: no network, no
model and no paid call. The fake step runs one shell command in a box, as the
real harness step runs the coding agent.
"""

from __future__ import annotations

import dataclasses
import logging
import math
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gepa.oa.config import OptimizeAnythingConfig
from sqlalchemy.engine import Engine

from core.billing.model_gateway import MCP_RELAY_ROUTE_KEY
from core.constants import PROGRESS_CANDIDATE, PROGRESS_CASE_SCORED
from core.exceptions import ServiceError
from core.models.blackbox import BLACKBOX_HARNESS_CUSTOM, BlackboxProposer
from core.sandbox.grants import Grant
from core.service_gateway.optimization.blackbox import autoresearch as ar_mod
from core.service_gateway.optimization.blackbox import loop_tools, native_engines
from core.service_gateway.optimization.blackbox.autoresearch import AutoResearchEngine
from core.service_gateway.optimization.blackbox.protocol import (
    EngineContext,
    EvalServer,
    FileTooLargeError,
    RepoSeed,
    Result,
    Task,
)
from core.service_gateway.optimization.blackbox.sandbox_contract import CommandResult
from core.storage.step_log_store import StepLogStore
from core.storage.tree_store import TreeStore
from core.worker.actors import User
from core.worker.engine_loop import EngineLoop, LoopStoppedError
from core.worker.tests import test_engine_loop as loop_tests
from core.worker.tests.test_engine_loop import (
    RUN_ID,
    _Boxes,
    _CountingSource,
    _Model,
    _new_generation,
    _store,
    _tree,
)

# The engine-loop fixtures: a SQLite file, its step log and tree store, and alice with a run budget.
engine = loop_tests.engine
step_log = loop_tests.step_log
trees = loop_tests.trees
owner = loop_tests.owner

_CASES = [{"id": "a"}, {"id": "b"}]
_LAB = ar_mod._REPO_LAB


class _Agent:
    """A fake harness proposer: each step runs one shell command in a box, with the engine's lab over the tree."""

    def __init__(self, command: str | None = None, cost: float = 0.0) -> None:
        """Set the command and the cost of each step.

        Args:
            command: The shell command; ``{n}`` is the round number and ``{x}`` is ``n`` times ``x``. ``None``
                changes nothing and opens no box.
            cost: The model spend that each step reports, in US dollars.
        """
        self.command = command
        self.cost = cost
        self.tasks: list[str] = []
        self.sessions: list[str | None] = []

    def __call__(self, ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Run one step with no lab files, as ``ctx.propose`` does.

        Args:
            ctx: The engine context.
            task_text: The task prompt.
            tree: The tree the step starts from.
            session: The engine's label for the step.

        Returns:
            The version, or ``tree`` when the step failed.
        """
        return self.in_lab(ctx, task_text, tree, ".propose", {}, session=session)[0]

    def in_lab(
        self,
        ctx: EngineContext,
        task_text: str,
        tree: str,
        lab: str,
        lab_files: Any,
        *,
        session: str | None = None,
    ) -> tuple[str, str | None]:
        """Put the lab over ``tree``, run the command once, and remove the lab from the tree it left.

        Args:
            ctx: The engine context.
            task_text: The round's task prompt.
            tree: The tree the step starts from.
            lab: The engine's lab folder.
            lab_files: The lab file bytes, keyed by path inside ``lab``.
            session: The engine's label for the step.

        Returns:
            The version and the step's last tree, or ``(tree, None)`` when the command failed, as the real step does.
        """
        self.tasks.append(task_text)
        self.sessions.append(session)
        if self.command is None:
            return tree, None
        assert ctx.run_command is not None
        found = re.search(r"This is round (\d+)", task_text)
        assert found is not None
        n = int(found.group(1))
        start = loop_tools.put_lab(ctx, tree, lab, dict(lab_files))
        result, after = ctx.run_command(start, self.command.format(n=n, x="x" * n), ())
        if result.exit_code != 0 or result.timed_out:
            return tree, None
        removed, version = ctx.run_command(after, f"rm -rf {lab}", ())
        return (version, after) if removed.exit_code == 0 else (tree, None)

    def cost_usd(self, session: str | None = None) -> float:
        """Return the fixed spend of one step, or of every step when ``session`` is ``None``.

        Args:
            session: The label of the step.

        Returns:
            The spend in US dollars.
        """
        return self.cost * (len(self.sessions) if session is None else self.sessions.count(session))


def _no_model(prompt: Any, tools: Any = None) -> Any:
    """Fail the test: the harness path never calls the engine loop's model.

    Args:
        prompt: Not used.
        tools: Not used.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("AutoResearch called the engine loop's model")


def _score_a_py(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
    """Score a version tree by the length of its ``a.py``.

    Args:
        loop: The engine loop.
        candidate: The version's tree id.
        case: Not used.

    Returns:
        The length and no side information.
    """
    del case
    return float(len(loop.read_file(candidate, "a.py") or b"")), {}


def _loop(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    *,
    generation: int = 1,
    spend: bool = False,
) -> tuple[EngineLoop, _Boxes]:
    """Start the run at a generation and build a loop over local boxes.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        generation: The job's execution generation.
        spend: Give the loop a fake model with a 1-cent reply; else the model fails the test.

    Returns:
        The loop and its box counter.
    """
    user, budget_generation = owner
    run = user.workspace().start_run(
        RUN_ID,
        step_log=step_log,
        execution_generation=generation,
        budget_generation=budget_generation,
        grant_list_id="grants-1",
        chunk_cents=10,
        lease_slices=4,
    )
    boxes = _Boxes()
    loop = EngineLoop(
        run,
        engine=engine,
        trees=trees,
        candidates=_CountingSource(boxes),
        metrics=_CountingSource(boxes),
        model=_Model(boxes) if spend else _no_model,
        model_max_cents=2,
        run_dir=tmp_path / f"loop-{generation}",
    )
    return loop, boxes


def _run(
    loop: EngineLoop,
    agent: _Agent,
    seed: str,
    *,
    events: list[tuple[str, dict[str, Any]]] | None = None,
    cases: list[Any] | None = None,
    max_evals: int = 20,
    stop_at_score: float | None = None,
    score: Callable[[EngineLoop, Any, Any], tuple[float | None, dict[str, Any]]] = _score_a_py,
) -> Result:
    """Run AutoResearch on the loop over a repository seed, with the fake agent as the harness step.

    Args:
        loop: The engine loop.
        agent: The fake harness step.
        seed: The seed tree id.
        events: A list that collects the progress events.
        cases: The task's cases; two cases when ``None``.
        max_evals: The scorer calls of the run.
        stop_at_score: The score that ends the run.
        score: The scorer.

    Returns:
        The engine's result.
    """
    sink = None if events is None else (lambda kind, data: events.append((kind, data)))
    ctx = loop.context(
        stop_at_score=stop_at_score, progress_callback=sink, repo_seed=RepoSeed(tree_id=seed), proposer=agent
    )
    task = Task("seed", cases=list(_CASES if cases is None else cases))
    return AutoResearchEngine().run(task, loop.server(score, max_evals=max_evals), ctx)


def _recorder(loop: EngineLoop, edit: Callable[[str, Any], Any] | None = None) -> list[str]:
    """Wrap the loop's command call: record each command, and let ``edit`` change its result.

    Args:
        loop: The engine loop; set the wrapper before the run builds its context.
        edit: Gets the command and its result, and returns the result to give back.

    Returns:
        The commands, in order.
    """
    run = loop.run
    commands: list[str] = []

    def recorded(
        tree_id: str,
        command: str,
        grants: tuple[Grant, ...] = (),
        *,
        timeout_seconds: float | None = None,
        env: Mapping[str, str] | None = None,
        login: bool = False,
    ) -> tuple[CommandResult, str]:
        """Record the command, run it, and edit its result.

        Args:
            tree_id: The tree to run in.
            command: The shell command.
            grants: The command's grants.
            timeout_seconds: The command's time limit.
            env: The command's environment.
            login: Whether the box mounts the CLI login.

        Returns:
            The command result and the tree it left.
        """
        commands.append(command)
        result, tree = run(tree_id, command, grants, timeout_seconds=timeout_seconds, env=env, login=login)
        return (result if edit is None else edit(command, result)), tree

    loop.run = recorded
    return commands


def test_a_context_without_the_worker_host_is_refused(tmp_path: Path) -> None:
    """A run outside the worker engine loop fails closed: no native box runs the engine (SKY-728).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    server = EvalServer(lambda candidate, example: (1.0, {}), max_evals=5)
    ctx = EngineContext(reflection_lm=str, run_dir=str(tmp_path))

    with pytest.raises(ServiceError, match="only on a repository in the worker engine loop"):
        AutoResearchEngine().run(Task("seed"), server, ctx)


@pytest.mark.parametrize("field", ["repo_seed", "proposer"])
def test_a_run_with_no_repository_or_no_harness_step_is_refused(
    field: str, owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The harness step is the only proposer, and it edits a repository tree, so a run needs both (SKY-1091).

    Args:
        field: The context field that the run leaves out.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, boxes = _loop(owner, engine, step_log, trees, tmp_path)
    agent = _Agent("printf x >> a.py")
    fields: dict[str, Any] = {"repo_seed": RepoSeed(tree_id=_tree(trees, "a.py", "a")), "proposer": agent}
    del fields[field]
    ctx = loop.context(**fields)

    with pytest.raises(ServiceError, match="only on a repository in the worker engine loop"):
        AutoResearchEngine().run(Task("seed", cases=list(_CASES)), loop.server(_score_a_py, max_evals=20), ctx)
    assert agent.tasks == []
    assert boxes.opened == 0


@pytest.mark.parametrize("every_case", [False, True])
def test_each_round_is_one_harness_step_and_the_engine_scores_its_tree_without_the_lab(
    every_case: bool,
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
) -> None:
    """Each round edits the leader's tree once; the engine sweeps the tree it leaves, without the lab, as one version.

    Round one's version is a metric error, on one case or on every case. It shows as a candidate with no score, and
    round two starts again from the seed. Round two's version reaches the target and is the final pick (SKY-825).

    Args:
        every_case: Give the metric error on every case, so the version has no finite mean.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    scored: list[tuple[str, str, float | None]] = []

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Score a version tree by the length of its ``a.py``, with a metric error at a length of two.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The length, or ``None`` for the metric error, and no side information.
        """
        assert loop.list_files(candidate, _LAB) is None
        text = (loop.read_file(candidate, "a.py") or b"").decode()
        value = None if len(text) == 2 and (every_case or case == _CASES[1]) else float(len(text))
        scored.append((candidate, text, value))
        return value, {}

    agent = _Agent(f"printf %s {{x}} >> a.py && printf '## Round {{n}}\\n' >> {_LAB}/notebook.md")
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    seed = _tree(trees, "a.py", "a")
    events: list[tuple[str, dict[str, Any]]] = []

    result = _run(loop, agent, seed, events=events, stop_at_score=3.0, score=score)

    # Round two appends to the seed, not to the metric-error version.
    assert [(text, value) for _, text, value in scored] == [
        ("a", 1.0),
        ("a", 1.0),
        ("ax", None if every_case else 2.0),
        ("ax", None),
        ("axx", 3.0),
        ("axx", 3.0),
    ]
    versions = list(dict.fromkeys(candidate for candidate, _, _ in scored))
    assert versions[0] == seed
    assert len(versions) == 3
    assert (result.best_candidate, result.best_score) == (versions[2], 3.0)
    assert agent.sessions == ["autoresearch-round1", "autoresearch-round2"]
    assert [data["score"] for kind, data in events if kind == PROGRESS_CANDIDATE] == [1.0, None, 3.0]
    # The agent's notebook comes back from each round's lab.
    notebook = next(tmp_path.rglob("lab/notebook.md")).read_text()
    assert "## Round 1" in notebook
    assert "## Round 2" in notebook
    # The seed's score is the baseline of round one, so its failed version is no raise of the leader.
    assert result.metadata["directives"] == ["survey", "explore"]


def test_the_task_text_and_the_lab_hold_the_prompt_the_brief_the_state_and_the_notebook(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The step gets the round's prompt and lab files as its task text, and the same files under the lab folder.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent(
        f"test -s {_LAB}/TASK.md && test -s {_LAB}/BRIEF.md && grep -q 'one full evaluation' {_LAB}/STATE.md "
        f"&& printf x >> a.py && printf carried >> {_LAB}/notebook.md"
    )
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    result = _run(loop, agent, _tree(trees, "a.py", "a"), stop_at_score=3.0)

    first, second = agent.tasks
    assert first.startswith("This is round 1 (survey). The working directory is the repository.")
    for name in ("TASK.md", "BRIEF.md", "STATE.md"):
        assert f"## `{_LAB}/{name}`" in first
    assert "The engine gives this round's version one full evaluation, of the 18 evaluation units left." in first
    assert "carried" in second
    assert loop.read_file(result.best_candidate, "a.py") == b"axx"


def test_a_round_starts_from_the_best_frontier_version(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Round one's version beats the seed, so round two's step edits round one's tree (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    scored: list[bytes | None] = []

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Record the scored ``a.py``, and score it by its length.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The length and no side information.
        """
        scored.append(loop.read_file(candidate, "a.py"))
        return _score_a_py(loop, candidate, case)

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    result = _run(loop, _Agent("printf %s {x} >> a.py"), _tree(trees, "a.py", "a"), stop_at_score=4.0, score=score)

    assert scored == [b"a", b"a", b"ax", b"ax", b"axxx", b"axxx"]
    assert loop.read_file(result.best_candidate, "a.py") == b"axxx"
    assert result.metadata["directives"] == ["survey", "exploit"]


def test_a_metric_error_with_no_cases_shows_as_a_candidate_with_no_score(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """With no cases, round one's version is a metric error: it still shows, with no score (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Give an ``a.py`` of length two a metric error, and score any other by its length.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The score, or ``None`` for the metric error, and no side information.
        """
        value, info = _score_a_py(loop, candidate, case)
        return (None if value == 2.0 else value), info

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    events: list[tuple[str, dict[str, Any]]] = []

    result = _run(
        loop,
        _Agent("printf %s {x} >> a.py"),
        _tree(trees, "a.py", "a"),
        events=events,
        cases=[],
        stop_at_score=3.0,
        score=score,
    )

    assert [data["score"] for kind, data in events if kind == PROGRESS_CANDIDATE] == [1.0, None, 3.0]
    assert loop.read_file(result.best_candidate, "a.py") == b"axx"


def test_a_round_that_changes_only_the_notebook_spends_no_budget_and_ends_the_run(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """A round that changes only the notebook leaves the seed's tree, which has its score: the run stops.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    seed = _tree(trees, "a.py", "a")

    result = _run(loop, _Agent(f"printf n >> {_LAB}/notebook.md"), seed)

    assert (result.best_candidate, result.total_evals, result.metadata["rounds"]) == (seed, 2, 1)


def test_a_failed_harness_step_logs_an_error_and_the_run_goes_on(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Round one's step fails, the run log names it, and round two still runs and raises the score (SKY-1170).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        caplog: Pytest's log capture.
    """
    caplog.set_level(logging.INFO, logger=native_engines.run_log.name)
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    seed = _tree(trees, "a.py", "a")

    result = _run(loop, _Agent("if [ {n} = 1 ]; then exit 1; fi; printf %s {x} >> a.py"), seed, stop_at_score=3.0)

    assert result.best_candidate != seed
    assert result.best_score == 3.0
    assert result.metadata["rounds"] == 2
    errors = [r for r in caplog.records if r.name == native_engines.run_log.name and r.levelno == logging.ERROR]
    assert [r.getMessage() for r in errors] == [
        "AutoResearch round1 left no version: the harness step failed, or the engine refused or lost its version. "
        "The run goes on with the next round."
    ]


def test_a_run_whose_steps_all_fail_ends_on_the_stale_rule_without_an_error(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Each failed round counts as a round with no better leader, so the run ends after four, with the seed.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    seed = _tree(trees, "a.py", "a")

    result = _run(loop, _Agent("printf x >> a.py; exit 1"), seed)

    assert (result.best_candidate, result.total_evals, result.metadata["rounds"]) == (seed, 2, 4)


def test_the_brief_states_the_notebook_size_limit_as_a_number() -> None:
    """The brief names the notebook limit from the constant next to the sentence that calls it the only memory."""
    engine = ar_mod._WorkerAutoResearch.__new__(ar_mod._WorkerAutoResearch)
    engine.example_ids = ["a", "b"]

    brief = engine._brief()

    assert "only memory that survives between rounds" in brief
    assert f"It holds at most {native_engines.MAX_CANDIDATE_BYTES:,} bytes" in brief


def test_an_oversize_notebook_comes_back_cut_with_a_marker_that_states_the_limit(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A notebook above the limit keeps its start and ends with a marker, so the next round still has its notes.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(native_engines, "MAX_CANDIDATE_BYTES", 200)
    agent = _Agent(
        f"printf %s {{x}} >> a.py && printf 'start of notes' >> {_LAB}/notebook.md "
        f"&& head -c 400 /dev/zero | tr '\\0' n >> {_LAB}/notebook.md"
    )
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    _run(loop, agent, _tree(trees, "a.py", "a"), stop_at_score=3.0)

    notebook = next(tmp_path.rglob("lab/notebook.md")).read_bytes()
    assert notebook.startswith(b"# Research notebook")
    assert b"start of notesnnn" in notebook
    assert notebook.endswith(b"[The engine cut this notebook at its limit of 200 bytes. Keep it shorter.]\n")
    assert len(notebook) <= 200


def test_a_notebook_too_large_to_load_keeps_only_the_marker() -> None:
    """A notebook above the read ceiling does not load, so the round gets back only the marker."""
    reads: list[int] = []

    def read_file(tree: str, path: str, max_bytes: int) -> bytes:
        """Refuse every read as too large.

        Args:
            tree: The tree.
            path: The file path.
            max_bytes: The read cap.

        Returns:
            Nothing; it always raises.

        Raises:
            FileTooLargeError: Always.
        """
        reads.append(max_bytes)
        raise FileTooLargeError(path, 10_000, max_bytes)

    cut = ar_mod._cut_notebook(read_file, "tree", "notebook.md", 1_000)

    assert cut == b"\n\n[The engine cut this notebook at its limit of 1,000 bytes. Keep it shorter.]\n"
    assert reads == [ar_mod._NOTEBOOK_READ_CEILING_FACTOR * 1_000]


def test_a_budget_that_cannot_score_a_version_stops_before_the_harness_step(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """After the seed's sweep, one evaluation is left for two cases, so no step starts.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent("printf x >> a.py")
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    seed = _tree(trees, "a.py", "a")

    result = _run(loop, agent, seed, max_evals=3)

    assert agent.tasks == []
    assert (result.best_candidate, result.total_evals) == (seed, 2)


def test_a_budget_that_cannot_score_the_seed_fails_the_run_before_any_harness_step(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """One evaluation is left for two cases, so the seed gets no sweep: the run ends with no step (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent("printf x >> a.py")
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    with pytest.raises(RuntimeError, match="needs 2 evaluation units to score the seed") as raised:
        _run(loop, agent, _tree(trees, "a.py", "a"), max_evals=1)
    # A BudgetExhaustedError would end a whole Auto run, not only this engine's lane.
    assert type(raised.value) is RuntimeError
    assert agent.tasks == []


def test_a_budget_that_scores_only_the_seed_ends_the_run_on_the_seed(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Two evaluations are left for two cases, so the seed gets its sweep and no step starts (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent("printf x >> a.py")
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    seed = _tree(trees, "a.py", "a")

    result = _run(loop, agent, seed, max_evals=2)

    assert agent.tasks == []
    assert (result.best_candidate, result.total_evals) == (seed, 2)


def test_a_version_past_the_evaluation_budget_ends_the_run_without_an_error(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The seed sweep takes two of four scorer calls; round two's version cannot get its full sweep.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent("printf x >> a.py")
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    result = _run(loop, agent, _tree(trees, "a.py", "a"), max_evals=4)

    assert loop.read_file(result.best_candidate, "a.py") == b"ax"
    assert (result.total_evals, result.metadata["rounds"]) == (4, 1)
    assert len(agent.tasks) == 1


def test_a_notebook_that_a_harness_step_deletes_does_not_come_back(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Round one writes the notebook and round two deletes it, so the local lab has no notebook after the run.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    command = (
        f"printf %s {{x}} >> a.py && if [ {{n}} = 1 ]; then printf n > {_LAB}/notebook.md; "
        f"else rm {_LAB}/notebook.md; fi"
    )
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    result = _run(loop, _Agent(command), _tree(trees, "a.py", "a"), stop_at_score=4.0)

    assert result.metadata["rounds"] == 2
    assert list(tmp_path.rglob("lab/notebook.md")) == []


def test_a_resume_replays_each_harness_step_with_no_box(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Each command of a harness step is a committed step, so a new generation replays the run with no box.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    seed = _tree(trees, "a.py", "a")
    first, first_boxes = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    live = _run(first, _Agent("printf x >> a.py"), seed, stop_at_score=4.0)
    assert first_boxes.opened > 0

    _new_generation(engine)
    loop, boxes = _loop(owner, engine, step_log, trees, tmp_path, generation=2)
    replayed = _run(loop, _Agent("printf x >> a.py"), seed, stop_at_score=4.0)
    loop.finish()

    assert (replayed.best_candidate, replayed.best_score) == (live.best_candidate, live.best_score)
    assert loop.read_file(replayed.best_candidate, "a.py") == b"axxx"
    assert boxes.opened == 0


@pytest.mark.parametrize("links", [{}, {_LAB: "a.py"}, {_LAB: "missing"}])
def test_a_repository_with_an_entry_at_the_lab_path_is_refused(
    links: dict[str, str],
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
) -> None:
    """The engine removes ``.autoresearch`` from each version, so a repository file or symlink there would be lost.

    Args:
        links: A symlink at the lab path, to a file or to a missing path; a file there when empty.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent("printf x >> a.py")
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    seed = _store(trees, {"a.py": b"a"} if links else {_LAB: b"a"}, links)

    with pytest.raises(ServiceError, match="lab"):
        _run(loop, agent, seed)
    assert agent.tasks == []


def test_a_lab_path_check_that_times_out_fails_without_blaming_the_repository(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The seed's lab-path check times out with exit code 1, so the error names the timeout, not a repository file.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent("printf x >> a.py")
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    _recorder(
        loop,
        lambda command, result: (
            dataclasses.replace(result, exit_code=1, timed_out=True) if command.startswith("test ! -e ") else result
        ),
    )

    with pytest.raises(ServiceError, match="the check timed out"):
        _run(loop, agent, _tree(trees, "a.py", "a"))
    assert agent.tasks == []


def test_a_task_that_holds_the_metric_source_is_refused(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """As in the native runtime, a task document that holds the metric source never reaches the harness step.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent("printf x >> a.py")
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    metric = "def score(candidate):\n    return len(candidate)"
    task = Task("seed", objective=f"Maximize this:\n{metric}", cases=list(_CASES), context={"metric_code": metric})
    ctx = loop.context(repo_seed=RepoSeed(tree_id=_tree(trees, "a.py", "a")), proposer=agent)

    with pytest.raises(ServiceError, match="metric source"):
        AutoResearchEngine().run(task, loop.server(_score_a_py, max_evals=20), ctx)
    assert agent.tasks == []


def test_the_state_budget_line_says_the_engine_gives_one_full_evaluation(tmp_path: Path) -> None:
    """A harness step cannot run the evaluator, so ``STATE.md`` names no round quota.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    config = OptimizeAnythingConfig(engine="autoresearch", run_dir=str(tmp_path), engine_config={"model": ""})
    ctx = EngineContext(reflection_lm=str, run_dir=str(tmp_path), repo_seed=RepoSeed(tree_id="t"))
    worker = ar_mod._WorkerAutoResearch(config, ctx)
    worker.example_ids = ["0", "1"]
    (worker.work_dir / "frontier").mkdir(parents=True)

    worker._write_state(SimpleNamespace(budget=SimpleNamespace(remaining=6)), "survey")

    budget = (worker.work_dir / "STATE.md").read_text(encoding="utf-8").split("## Budget\n\n")[1].split("\n")[0]
    assert budget == "- The engine gives this round's version one full evaluation, of the 6 evaluation units left."


def test_a_run_never_gets_the_combine_directive(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Round one's version beats the seed on one case and loses on the other, so the frontier holds two versions.

    A harness step sees only the leader's tree, so it cannot combine two versions (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Score case ``a`` by the length of ``a.py``, and case ``b`` by ten less half that length.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The score and no side information.
        """
        length, info = _score_a_py(loop, candidate, case)
        return (length if case == _CASES[0] else 10.0 - length / 2), info

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    result = _run(loop, _Agent("printf x >> a.py"), _tree(trees, "a.py", "a"), stop_at_score=5.7, score=score)

    assert loop.read_file(result.best_candidate, "a.py") == b"axx"
    assert result.metadata["directives"] == ["survey", "exploit"]


def test_the_result_names_the_upstream_source_and_revision(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The result metadata names the AutoResearch source and version, as the native runtime's result does.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    result = _run(loop, _Agent("printf x >> a.py"), _tree(trees, "a.py", "a"), stop_at_score=2.0)

    assert result.metadata["upstream_source"] == f"skynet:autoresearch@{native_engines.AUTORESEARCH_VERSION}"
    assert result.metadata["upstream_revision"] == native_engines.AUTORESEARCH_VERSION


def _harness_options(
    entry: str,
    setup: list[str],
    *,
    budget_route: dict[str, Any] | None = None,
    max_token_cost: float | None = None,
) -> SimpleNamespace:
    """Build the native options of a run whose ``[proposer] entry`` is a shell command.

    Args:
        entry: The ``[proposer] entry`` command.
        setup: The ``[proposer] setup`` argv.
        budget_route: The run's budget route, or ``None`` for an unprotected run.
        max_token_cost: The proposer spend cap in US dollars, or ``None``.

    Returns:
        The options that :class:`loop_tools.HarnessProposer` reads.
    """
    return SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command=entry),
        reasoning_effort=None,
        max_token_cost=max_token_cost,
        gateway=SimpleNamespace(url="https://gw.example/v1", api_key="managed-key"),
        budget_route=budget_route,
        repo={"file_proposer": True, "proposer_setup": setup, "proposer_hosts": []},
    )


def test_each_round_of_the_real_harness_step_gets_the_setup_output(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The ``[proposer] setup`` output is in every round's tree and in no version (SKY-1091 review).

    The setup adds the ``deps`` root once. The entry fails when ``deps`` is missing, so each round that edits
    ``a.py`` proves that its start tree had the setup output.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    entry = f"test -f deps/lib && printf x >> a.py && printf n >> {_LAB}/notebook.md"
    options = _harness_options(entry, ["sh", "-c", "mkdir deps && printf lib > deps/lib"])
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    ctx = loop.context(
        stop_at_score=3.0,
        repo_seed=RepoSeed(tree_id=_tree(trees, "a.py", "a")),
        proposer=loop_tools.HarnessProposer(),
        native_options=options,
    )

    result = AutoResearchEngine().run(Task("seed", cases=list(_CASES)), loop.server(_score_a_py, max_evals=20), ctx)

    best = result.best_candidate
    assert isinstance(best, str)
    assert loop.read_file(best, "a.py") == b"axx"
    assert result.metadata["rounds"] == 2
    assert loop.list_files(best, "deps") is None
    assert loop.list_files(best, _LAB) is None


def test_a_run_with_proposer_services_is_refused(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The harness step gets no service list, so a run that names ``[proposer] services`` fails before any step.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    agent = _Agent("printf x >> a.py")
    route = {MCP_RELAY_ROUTE_KEY: {"services": ["search"]}}
    loop, boxes = _loop(owner, engine, step_log, trees, tmp_path)
    ctx = loop.context(
        repo_seed=RepoSeed(tree_id=_tree(trees, "a.py", "a")),
        proposer=agent,
        native_options=_harness_options("true", [], budget_route=route),
    )

    with pytest.raises(ServiceError, match=r"^AutoResearch .*cannot apply these settings: services\."):
        AutoResearchEngine().run(Task("seed", cases=list(_CASES)), loop.server(_score_a_py, max_evals=20), ctx)
    assert agent.tasks == []
    assert boxes.opened == 0


def test_the_step_cost_is_the_round_cost(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Each round reports its own step's spend, and the result sums it.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    result = _run(loop, _Agent("printf x >> a.py", cost=0.25), _tree(trees, "a.py", "a"), stop_at_score=3.0)

    assert result.metadata["rounds"] == 2
    assert result.metadata["proposer_cost_usd"] == pytest.approx(0.5)


def _run_with_spend(loop: EngineLoop, seed: str, cap: float, monkeypatch: pytest.MonkeyPatch) -> Result:
    """Run AutoResearch with the real harness proposer; each entry step spends one cent of the run budget.

    The wrapper asks the loop's model once before each entry command, so the spend is a committed step between the
    step's two room reads, as an agent's model calls are.

    Args:
        loop: The engine loop, with a spending model.
        seed: The seed tree id.
        cap: The proposer spend cap in US dollars.
        monkeypatch: Pytest's monkeypatch, which wraps the loop's command runner.

    Returns:
        The engine's result.
    """
    run = loop.run

    def spending(tree_id: str, command: str, grants: tuple[Any, ...], **kwargs: Any) -> Any:
        """Spend one cent before the entry command, then run the command.

        Args:
            tree_id: The tree to run in.
            command: The shell command.
            grants: The command's grants.
            **kwargs: The time limit and the environment.

        Returns:
            The command result and the tree it left.
        """
        if "ASCENT_TASK" in command:
            loop.model("spend")
        return run(tree_id, command, grants, **kwargs)

    monkeypatch.setattr(loop, "run", spending)
    ctx = loop.context(
        repo_seed=RepoSeed(tree_id=seed),
        proposer=loop_tools.HarnessProposer(),
        native_options=_harness_options("printf x >> a.py", [], max_token_cost=cap),
    )
    return AutoResearchEngine().run(Task("seed", cases=list(_CASES)), loop.server(_score_a_py, max_evals=20), ctx)


def test_the_proposer_budget_stops_the_rounds_and_a_resume_gets_the_same_cost(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each step spends one cent, so a cap of 1.5 cents stops the run after round two, with evaluations left.

    The step's cost is the drop of the committed room reads, so a new generation replays the same cost with no box.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's monkeypatch.
    """
    seed = _tree(trees, "a.py", "a")
    first, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1, spend=True)
    live = _run_with_spend(first, seed, 0.015, monkeypatch)

    assert live.metadata["rounds"] == 2
    assert live.metadata["proposer_cost_usd"] == pytest.approx(0.02)
    assert live.total_evals == 6
    best = live.best_candidate
    assert isinstance(best, str)
    assert first.read_file(best, "a.py") == b"axx"

    _new_generation(engine)
    loop, boxes = _loop(owner, engine, step_log, trees, tmp_path, generation=2, spend=True)
    replayed = _run_with_spend(loop, seed, 0.015, monkeypatch)
    loop.finish()

    assert replayed.metadata["proposer_cost_usd"] == live.metadata["proposer_cost_usd"]
    assert (replayed.best_candidate, replayed.metadata["rounds"]) == (live.best_candidate, 2)
    assert boxes.opened == 0


def test_a_stop_during_the_harness_step_ends_the_run(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """A user or budget stop in the real harness step goes up to the run: no sweep and no next round follow.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """

    def stop(command: str, result: Any) -> Any:
        """Stop the loop in the entry command, as a user stop or a refused budget does.

        Args:
            command: The shell command.
            result: The command result.

        Returns:
            The command result, for any other command.

        Raises:
            LoopStoppedError: For the entry command.
        """
        if "ASCENT_TASK" in command:
            raise LoopStoppedError("The user stopped the run.")
        return result

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    commands = _recorder(loop, stop)
    scored: list[Any] = []

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Record the scored version, and score it by the length of its ``a.py``.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The length and no side information.
        """
        scored.append(candidate)
        return _score_a_py(loop, candidate, case)

    seed = _tree(trees, "a.py", "a")
    ctx = loop.context(
        repo_seed=RepoSeed(tree_id=seed),
        proposer=loop_tools.HarnessProposer(),
        native_options=_harness_options("printf x >> a.py", []),
    )

    with pytest.raises(LoopStoppedError, match="The user stopped the run"):
        AutoResearchEngine().run(Task("seed", cases=list(_CASES)), loop.server(score, max_evals=20), ctx)

    assert scored == [seed, seed]
    assert "ASCENT_TASK" in commands[-1]


def test_a_stop_during_a_sweep_ends_the_run(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """A user or budget stop in the scorer goes up to the run from the round's sweep: no next round follows.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Score the seed by the length of its ``a.py``, and stop the loop on round one's version.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The seed's length and no side information.

        Raises:
            LoopStoppedError: For round one's version.
        """
        value, info = _score_a_py(loop, candidate, case)
        if value == 2.0:
            raise LoopStoppedError("The user stopped the run.")
        return value, info

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    agent = _Agent("printf %s {x} >> a.py")

    with pytest.raises(LoopStoppedError, match="The user stopped the run"):
        _run(loop, agent, _tree(trees, "a.py", "a"), stop_at_score=3.0, score=score)

    assert agent.sessions == ["autoresearch-round1"]


@pytest.mark.parametrize("bad", [None, math.inf, math.nan])
def test_a_score_that_is_not_finite_never_becomes_the_best(
    bad: float | None, owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """With no cases, a crashed, infinite or NaN score is no improvement; a later finite score is the best.

    Args:
        bad: The score that is not finite.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    scores = iter([bad, 1.0])
    server = loop.server(lambda _loop, _candidate, _case: (next(scores), {}), max_evals=20)
    adapter = ar_mod._UpstreamServer(server, Task("seed"), loop.context())

    assert adapter.evaluate("first")[0] == -math.inf
    assert (adapter.best_candidate, adapter.best_score) == (None, None)

    adapter.evaluate("second")
    assert (adapter.best_candidate, adapter.best_score) == ("second", 1.0)


@pytest.mark.parametrize("bad", [math.inf, math.nan])
def test_a_score_that_is_not_finite_neither_stops_the_run_nor_leads_it(
    bad: float, owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Round one's version scores infinite or NaN on every case: it does not reach the target and does not lead.

    Round two starts again from the seed, so its version is ``axx`` and not ``axxx``, and it is the final pick.

    Args:
        bad: The score that is not finite.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Score an ``a.py`` of length two as not finite, and any other by its length.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The score and no side information.
        """
        value, info = _score_a_py(loop, candidate, case)
        return (bad if value == 2.0 else value), info

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    events: list[tuple[str, dict[str, Any]]] = []

    result = _run(
        loop, _Agent("printf %s {x} >> a.py"), _tree(trees, "a.py", "a"), events=events, stop_at_score=3.0, score=score
    )

    best = result.best_candidate
    assert isinstance(best, str)
    assert loop.read_file(best, "a.py") == b"axx"
    assert (result.best_score, result.metadata["rounds"]) == (3.0, 2)
    assert [data["score"] for kind, data in events if kind == PROGRESS_CANDIDATE] == [1.0, None, 3.0]


@pytest.mark.parametrize("bad", [None, math.nan, math.inf])
def test_a_best_version_with_a_crashed_case_has_no_score(
    bad: float | None, owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Every version crashes on one case: the result is the seed, with no score.

    With no fully scored sweep, the native ranking picks the seed over a later version with a higher filled mean. A
    NaN or infinite case score is a crash, as a metric error is (SKY-350, SKY-367, SKY-751).

    Args:
        bad: The crashed case's score: a metric error, NaN or infinity.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Crash on the second case, and score the first by the length of ``a.py``.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The score, or ``bad`` for a crash, and no side information.
        """
        value, info = _score_a_py(loop, candidate, case)
        return (bad if case == _CASES[1] else value), info

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    events: list[tuple[str, dict[str, Any]]] = []

    result = _run(
        loop, _Agent("printf %s {x} >> a.py"), _tree(trees, "a.py", "a"), events=events, max_evals=4, score=score
    )

    best = result.best_candidate
    assert isinstance(best, str)
    assert loop.read_file(best, "a.py") == b"a"
    assert (result.best_score, result.metadata["rounds"]) == (None, 1)
    assert [(data["score"], data["per_example"]) for kind, data in events if kind == PROGRESS_CANDIDATE] == [
        (None, []),
        (None, []),
    ]


def test_a_run_with_no_finite_score_fails_and_reports_no_minus_infinity(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """With a scorer that always crashes, the run has no best version and fails loudly, with no ``-inf`` score.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    with pytest.raises(RuntimeError, match="without scoring any candidate") as raised:
        _run(
            loop,
            _Agent("printf %s {x} >> a.py"),
            _tree(trees, "a.py", "a"),
            cases=[],
            max_evals=2,
            score=lambda _loop, _candidate, _case: (None, {}),
        )

    assert "inf" not in str(raised.value)


def test_a_tie_on_the_best_score_keeps_the_first_candidate(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """With no cases, a later candidate with the same score does not replace the best one.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    server = loop.server(lambda _loop, _candidate, _case: (1.0, {}), max_evals=20)
    adapter = ar_mod._UpstreamServer(server, Task("seed"), loop.context())

    adapter.evaluate("first")
    adapter.evaluate("second")

    assert (adapter.best_candidate, adapter.best_score) == ("first", 1.0)


def _run_log(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    """Return the run-log fields of the AutoResearch log records, in order.

    Args:
        caplog: Pytest's log capture.

    Returns:
        The ``run_log`` dict of each record that has one.
    """
    fields = (getattr(record, "run_log", None) for record in caplog.records if record.name == ar_mod.logger.name)
    return [entry for entry in fields if isinstance(entry, dict)]


def test_each_scored_case_and_version_writes_the_native_run_log_events(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A full sweep logs ``case.scored`` for each case and ``candidate.scored`` once, as the native runner does.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        caplog: Pytest's log capture.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)

    with caplog.at_level(logging.INFO, logger=ar_mod.logger.name):
        _run(loop, _Agent("printf %s {x} >> a.py"), _tree(trees, "a.py", "a"), stop_at_score=2.0)

    logged = [(entry["event"], entry["candidate"], entry["case"], entry["fields"]) for entry in _run_log(caplog)]
    assert logged == [
        ("case.scored", "0", "0", {"score": 1.0, "total": 2}),
        ("case.scored", "0", "1", {"score": 1.0, "total": 2}),
        ("candidate.scored", "0", None, {"score": 1.0, "total_evals": 2}),
        ("case.scored", "1", "0", {"score": 2.0, "total": 2}),
        ("case.scored", "1", "1", {"score": 2.0, "total": 2}),
        ("candidate.scored", "1", None, {"score": 2.0, "total_evals": 4}),
    ]


@pytest.mark.parametrize("bad", [None, math.nan])
def test_a_crashed_case_of_a_full_sweep_writes_no_case_event(
    bad: float | None,
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A case that crashes or scores NaN gets no ``case.scored`` log line or event; the other case still does.

    Args:
        bad: The crashed case's score: a metric error or NaN.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        caplog: Pytest's log capture.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Crash on the second case, and score the first by the length of ``a.py``.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The score, or ``bad`` for a crash, and no side information.
        """
        value, info = _score_a_py(loop, candidate, case)
        return (bad if case == _CASES[1] else value), info

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path)
    events: list[tuple[str, dict[str, Any]]] = []

    with caplog.at_level(logging.INFO, logger=ar_mod.logger.name):
        _run(loop, _Agent("printf %s {x} >> a.py"), _tree(trees, "a.py", "a"), events=events, max_evals=4, score=score)

    logged = [(entry["candidate"], entry["case"]) for entry in _run_log(caplog) if entry["event"] == "case.scored"]
    assert logged == [("0", "0"), ("1", "0")]
    scored = [(data["trial"], data["example_id"]) for kind, data in events if kind == PROGRESS_CASE_SCORED]
    assert scored == [(0, "0"), (1, "0")]
