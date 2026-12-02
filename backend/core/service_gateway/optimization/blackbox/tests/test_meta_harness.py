"""Tests for Meta-Harness in the worker engine loop (SKY-722, SKY-1092).

The tests use the real engine loop over a SQLite file, local subprocess boxes,
a fake ``ctx.propose`` that runs one scripted command, and a pure Python
scorer: no network, no real agent and no paid call.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from gepa.oa.budget import BudgetExhausted
from gepa.oa.config import OptimizeAnythingConfig
from sqlalchemy.engine import Engine

from core.billing.usage_tags import current_tags
from core.constants import PROGRESS_CANDIDATE, PROGRESS_CASE_SCORED, PROGRESS_MINIBATCH
from core.exceptions import ServiceError
from core.service_gateway.optimization.blackbox import auto, native_engines
from core.service_gateway.optimization.blackbox import meta_harness as meta_mod
from core.service_gateway.optimization.blackbox.meta_harness import MetaHarnessEngine
from core.service_gateway.optimization.blackbox.protocol import (
    BudgetExhaustedError,
    EngineContext,
    EvalServer,
    ModelReply,
    RepoSeed,
    Result,
    Task,
)
from core.service_gateway.optimization.blackbox.registry import EngineCapabilities
from core.service_gateway.optimization.blackbox.upstream import upstream_server, upstream_task
from core.storage.step_log_store import StepLogStore
from core.storage.tree_store import TreeStore
from core.worker.actors import User
from core.worker.engine_loop import EngineLoop
from core.worker.tests import test_engine_loop as loop_tests
from core.worker.tests.test_engine_loop import (
    RUN_ID,
    _Boxes,
    _CountingSource,
    _new_generation,
    _steps,
    _store,
    _tree,
    _WorkerDiedError,
)

# The engine-loop fixtures: a SQLite file, its step log and tree store, and alice with a run budget.
engine = loop_tests.engine
step_log = loop_tests.step_log
trees = loop_tests.trees
owner = loop_tests.owner

_CASES = [{"id": "a"}, {"id": "b"}]
_LOGS = ".meta-harness/logs/run"


def _no_model(prompt: str | list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> ModelReply:
    """Fail the test: the engine makes no model call of its own; the agent in ``ctx.propose`` does.

    Args:
        prompt: Not used.
        tools: Not used.

    Raises:
        AssertionError: Always.
    """
    del prompt, tools
    raise AssertionError("Meta-Harness must not call the model itself")


class _Propose:
    """A fake ``ctx.propose``: one scripted command over the tree, as the real harness step runs one agent."""

    def __init__(self, *, command: str | None = None, die_at: int | None = None) -> None:
        """Set the script.

        Args:
            command: The command of every session; ``None`` appends ``x`` times the iteration number to ``a.py``
                and writes a report and the notes.
            die_at: The index of the call in which the worker dies; ``None`` never dies.
        """
        self.command = command
        self.die_at = die_at
        self.tasks: list[str] = []
        self.workspaces: list[list[str] | None] = []

    def __call__(self, ctx: EngineContext, task_text: str, tree: str) -> str:
        """Run one session, and return its tree, or ``tree`` when the command fails, as the real step does.

        Args:
            ctx: The engine context, with its command call.
            task_text: The task prompt.
            tree: The start tree.

        Returns:
            The tree after the command.

        Raises:
            _WorkerDiedError: In the call at ``die_at``.
        """
        assert ctx.run_command is not None
        assert ctx.list_files is not None
        if len(self.tasks) == self.die_at:
            raise _WorkerDiedError
        self.tasks.append(task_text)
        self.workspaces.append(ctx.list_files(tree, ".meta-harness"))
        command = self.command
        if command is None:
            n = int(re.search(r"Run iteration (\d+)", task_text).group(1))
            pending = json.dumps({"candidates": [{"name": "ignored", "hypothesis": f"h{n}", "axis": "exploration"}]})
            command = (
                f"printf %s {'x' * n} >> a.py && printf 'report {n}' > {_LOGS}/reports/iter{n}.md"
                f" && printf '%s' '{pending}' > {_LOGS}/pending_eval.json"
            )
        result, after = ctx.run_command(tree, command)
        return after if result.ok else tree


def _score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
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
    generation: int,
) -> tuple[EngineLoop, _Boxes]:
    """Start the run at a generation and build a loop over local boxes, with a model that must not be called.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        generation: The job's execution generation.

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
        model=_no_model,
        model_max_cents=2,
        run_dir=tmp_path / f"loop-{generation}",
    )
    return loop, boxes


def _run(
    loop: EngineLoop,
    seed: str,
    propose: _Propose,
    *,
    events: list[tuple[str, dict[str, Any]]] | None = None,
    scorer: Any = _score,
    max_evals: int = 20,
) -> Result:
    """Run Meta-Harness for two iterations on a repository seed, with the fake propose step.

    Args:
        loop: The engine loop.
        seed: The seed tree.
        propose: The fake ``ctx.propose``.
        events: A list that collects the progress events.
        scorer: The step scorer.
        max_evals: The scorer-run budget.

    Returns:
        The engine's result.
    """
    sink = None if events is None else (lambda kind, data: events.append((kind, data)))
    ctx = loop.context(max_iterations=2, progress_callback=sink, repo_seed=RepoSeed(tree_id=seed), proposer=propose)
    return MetaHarnessEngine().run(Task(seed, cases=list(_CASES)), loop.server(scorer, max_evals=max_evals), ctx)


def _worker(loop: EngineLoop, trees: TreeStore, tmp_path: Path) -> Any:
    """Build the worker engine over the loop on a repository seed, with its work folders in place.

    Args:
        loop: The engine loop.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.

    Returns:
        The worker engine.
    """
    config = OptimizeAnythingConfig(engine="meta_harness", run_dir=str(tmp_path / "mh"), engine_config={"model": ""})
    ctx = loop.context(repo_seed=RepoSeed(tree_id=_tree(trees, "a.py", "a")))
    worker = meta_mod._WorkerMetaHarness(config, ctx)
    worker.logs_dir.mkdir(parents=True)
    (worker.work_dir / "agents").mkdir()
    return worker


def test_a_context_outside_the_worker_engine_loop_is_refused(tmp_path: Path) -> None:
    """A run outside the worker engine loop fails closed: no native box runs the engine (SKY-728).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    server = EvalServer(lambda candidate, example: (1.0, {}), max_evals=5)
    ctx = EngineContext(reflection_lm=str, run_dir=str(tmp_path))

    with pytest.raises(ServiceError, match="only on a repository run in the worker engine loop"):
        MetaHarnessEngine().run(Task("seed"), server, ctx)


@pytest.mark.parametrize("missing", ["repo_seed", "proposer"])
def test_a_run_with_no_repository_or_no_propose_step_is_refused(
    missing: str,
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
) -> None:
    """Each session is one ``ctx.propose`` step on a repository, so a run without either fails before any box.

    Args:
        missing: The context field that the run does not get.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, boxes = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    propose = _Propose()
    fields: dict[str, Any] = {"repo_seed": RepoSeed(tree_id=_tree(trees, "a.py", "a")), "proposer": propose}
    del fields[missing]

    with pytest.raises(ServiceError, match="only on a repository run in the worker engine loop"):
        MetaHarnessEngine().run(
            Task("seed", cases=list(_CASES)), loop.server(_score, max_evals=20), loop.context(**fields)
        )
    assert propose.tasks == []
    assert boxes.opened == 0


@pytest.mark.parametrize("every_case", [False, True])
def test_each_session_is_one_propose_step_and_each_tree_is_scored(
    every_case: bool,
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
) -> None:
    """Each session edits the leader's tree; the tree it leaves, without the workspace, is one benchmarked version.

    Iteration one's version is a metric error, on one case or on every case. It shows as a candidate with no score,
    and iteration two starts again from the seed. Iteration two's version is the final pick (SKY-825).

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
        assert loop.list_files(candidate, ".meta-harness") is None
        text = (loop.read_file(candidate, "a.py") or b"").decode()
        value = None if len(text) == 2 and (every_case or case == _CASES[1]) else float(len(text))
        scored.append((candidate, text, value))
        return value, {}

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")
    events: list[tuple[str, dict[str, Any]]] = []
    propose = _Propose()

    result = _run(loop, seed, propose, events=events, scorer=score)

    # Iteration two appends to the seed, not to the metric-error version.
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
    assert [data["score"] for kind, data in events if kind == PROGRESS_CANDIDATE] == [1.0, None, 3.0]
    assert len(propose.tasks) == 2
    logs = next(tmp_path.rglob("meta_harness/logs/run"))
    rows = [json.loads(line) for line in (logs / "evolution_summary.jsonl").read_text().splitlines()]
    assert [(row["system"], row["hypothesis"]) for row in rows] == [("iter1", "h1"), ("iter2", "h2")]
    # The summary rows go into the next session's tree, so a clock value would make a resume differ.
    assert all("timing_s" not in row for row in rows)
    assert (logs / "reports" / "iter1.md").read_text() == "report 1"
    assert result.metadata["session_ids"] == ["iter1", "iter2"]


def test_the_task_text_and_the_start_tree_hold_the_workspace(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The task text holds the skill, the prompt and ``task.md``; the tree holds the workspace with no ``agents/``.

    The local ``agents/`` files hold tree ids, so they stay out. A tree holds only files, so each empty layout
    folder gets a marker and the agent can write into it.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    propose = _Propose()

    _run(loop, _tree(trees, "a.py", "a"), propose)

    task = propose.tasks[0]
    assert "Run iteration 1" in task
    assert "scratch file under `.meta-harness/scratch/`" in task
    assert "## `.meta-harness/task.md`" in task
    workspace = propose.workspaces[0]
    assert workspace is not None
    assert ".meta-harness/task.md" in workspace
    assert f"{_LOGS}/reports/.keep" in workspace
    assert not any(path.startswith(".meta-harness/agents") for path in workspace)


def test_a_repository_iteration_starts_from_the_best_frontier_version(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Iteration one's version beats the seed, so iteration two edits iteration one's tree (SKY-825).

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
            case: Not used.

        Returns:
            The length and no side information.
        """
        del case
        text = loop.read_file(candidate, "a.py")
        scored.append(text)
        return float(len(text or b"")), {}

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)

    result = _run(loop, _tree(trees, "a.py", "a"), _Propose(), scorer=score)

    # Iteration two appends ``xx`` to iteration one's ``ax``, not to the seed's ``a``.
    assert scored == [b"a", b"a", b"ax", b"ax", b"axxx", b"axxx"]
    assert loop.read_file(result.best_candidate, "a.py") == b"axxx"


def test_a_run_killed_mid_climb_resumes_and_replays_the_committed_session(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Kill the worker in the second session, then resume: the first session's command comes back from the log.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    seed = _tree(trees, "a.py", "a")
    first, first_boxes = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    with pytest.raises(_WorkerDiedError):
        _run(first, seed, _Propose(die_at=1))
    # The seed's visible tree, the first session's command and the lab drop each commit one step.
    assert [generation for _, _, generation in _steps(engine)] == [1, 1, 1]
    assert first_boxes.opened == 3

    _new_generation(engine)
    loop, boxes = _loop(owner, engine, step_log, trees, tmp_path, generation=2)
    result = _run(loop, seed, _Propose())

    assert loop.read_file(result.best_candidate, "a.py") == b"axxx"
    # The first three steps come back from the log; only the second session and its lab drop open boxes.
    assert boxes.opened == 2
    steps = _steps(engine)
    assert {kind for _, kind, _ in steps} == {"command"}
    assert [generation for _, _, generation in steps] == [1, 1, 1, 2, 2]


def test_a_failed_propose_step_leaves_the_seed_best_and_the_run_goes_on(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """A failed step returns its start tree, so the iteration gets no candidate and the seed stays best.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")
    propose = _Propose(command="printf x >> a.py; exit 1")

    result = _run(loop, seed, propose)

    assert len(propose.tasks) == 2
    assert (result.best_candidate, result.total_evals) == (seed, 2)
    assert result.metadata["iterations"] == 2
    assert result.metadata["session_ids"] == ["iter1", "iter2"]


def test_a_repository_session_that_changes_nothing_gives_no_candidate(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """A session that leaves the leader's files as they were gives no new version, so nothing is benchmarked.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")
    propose = _Propose(command="mkdir -p .meta-harness/scratch && printf s > .meta-harness/scratch/s.txt")

    result = _run(loop, seed, propose)

    assert (result.best_candidate, result.best_score, result.total_evals) == (seed, 1.0, 2)


def test_a_budget_that_cannot_score_the_seed_fails_the_run_before_any_session(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """One evaluation is left for two cases, so the seed gets no sweep: the run ends with no session (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    propose = _Propose()

    with pytest.raises(RuntimeError, match="needs 2 evaluation units to score the seed") as raised:
        _run(loop, _tree(trees, "a.py", "a"), propose, max_evals=1)
    # A BudgetExhaustedError would end a whole Auto run, not only this engine's lane.
    assert type(raised.value) is RuntimeError
    assert propose.tasks == []


@pytest.mark.parametrize("max_evals", [2, 3])
def test_a_budget_with_no_room_for_a_sweep_after_the_seed_ends_on_the_seed(
    max_evals: int,
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
) -> None:
    """After the seed's two-case sweep, fewer than two scorer calls are left: no session starts (SKY-825).

    Args:
        max_evals: The scorer-run budget.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")
    propose = _Propose()

    result = _run(loop, seed, propose, max_evals=max_evals)

    assert (result.best_candidate, result.total_evals) == (seed, 2)
    assert result.metadata["stop_reason"] == "eval_budget"
    assert propose.tasks == []


def test_a_run_with_no_scorer_call_left_is_refused(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """With no scorer call left, the run fails on the budget before any session.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    propose = _Propose()

    with pytest.raises(BudgetExhaustedError):
        _run(loop, _tree(trees, "a.py", "a"), propose, max_evals=0)
    assert propose.tasks == []


def test_an_auto_lane_that_cannot_score_the_seed_loses_and_the_run_continues(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lane with one evaluation for two cases loses at -inf and does not end the Auto run (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's patch fixture.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")
    propose = _Propose()
    ctx = loop.context(max_iterations=2, repo_seed=RepoSeed(tree_id=seed), proposer=propose)
    task = Task(seed, cases=list(_CASES))
    monkeypatch.setattr(auto, "get_engine", lambda name, caps: MetaHarnessEngine())
    lanes: list[auto.LaneOutcome] = []
    lane = auto._LaneEngine("meta_harness", "explore", ctx, EngineCapabilities(), lanes, None, itertools.count())

    result = lane.run(upstream_task(task, "lane"), upstream_server(task, loop.server(_score, max_evals=1), ctx))

    assert (result.best_candidate, result.best_score, result.total_evals) == (seed, -math.inf, 0)
    assert lanes[0].status == "failed"
    assert "needs 2 evaluation units to score the seed" in str(lanes[0].error)
    assert propose.tasks == []


def test_a_repository_with_a_file_at_the_workspace_path_is_refused(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The engine removes ``.meta-harness`` from each version, so a repository file there would be lost.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    propose = _Propose()

    with pytest.raises(ServiceError, match="lab"):
        _run(loop, _store(trees, {".meta-harness/x.txt": b"a"}), propose)
    assert propose.tasks == []


def test_the_repository_skill_and_prompt_point_into_the_workspace_folder(tmp_path: Path) -> None:
    """The agent edits the repository, and the workspace files are under ``.meta-harness/``.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    config = OptimizeAnythingConfig(engine="meta_harness", run_dir=str(tmp_path), engine_config={"model": ""})
    ctx = EngineContext(reflection_lm=str, run_dir=str(tmp_path), repo_seed=RepoSeed(tree_id="t"))
    worker = meta_mod._WorkerMetaHarness(config, ctx)
    skill = worker.skill()
    prompt = worker._task_prompt(1)

    assert worker.candidates_per_iter == 1
    assert "agents/<name>.txt" not in skill
    # ``/tmp`` does not persist between steps, so scratch files stay in the workspace.
    assert "/tmp/" not in skill
    assert "scratch file under `.meta-harness/scratch/`" in skill
    # The session gets only the leader's tree, so it cannot take code from candidate A and candidate B.
    assert "Combining candidates is valid" not in skill
    assert (
        "Reuse an idea from another candidate only through its hypothesis in `evolution_summary.jsonl` and its "
        "feedback in `results/<candidate>/val.json`"
    ) in skill
    assert "`.meta-harness/logs/run/pending_eval.json`" in prompt
    assert "`.meta-harness/.claude/skills/meta-harness/SKILL.md`" in prompt


def test_a_task_that_holds_the_metric_source_is_refused(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """As in the native runtime, a task document that holds the metric source never reaches the workspace.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")
    propose = _Propose()
    metric = "def score(candidate):\n    return len(candidate)"
    task = Task(seed, objective=f"Maximize this:\n{metric}", cases=list(_CASES), context={"metric_code": metric})
    ctx = loop.context(max_iterations=2, repo_seed=RepoSeed(tree_id=seed), proposer=propose)

    with pytest.raises(ServiceError, match="metric source"):
        MetaHarnessEngine().run(task, loop.server(_score, max_evals=20), ctx)
    assert propose.tasks == []


def test_the_climb_view_gets_its_progress_events(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each benchmarked version sends its scored cases, its notes and one candidate event, as the native runtime does.

    Each scorer call runs in the candidate's and case's scope, and the run log gets the native typed events.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        caplog: Pytest's log capture.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    events: list[tuple[str, dict[str, Any]]] = []
    scopes: list[tuple[str | None, str | None]] = []

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Score by the length of ``a.py``, keep the scope tags of the call, and leave a note.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: Not used.

        Returns:
            The length and a feedback note.
        """
        tags = current_tags()
        scopes.append((tags.get("candidate"), tags.get("case")))
        value, _ = _score(loop, candidate, case)
        return value, {"feedback": f"length {value:.0f}"}

    with caplog.at_level(logging.INFO, logger=meta_mod.logger.name):
        _run(loop, _tree(trees, "a.py", "a"), _Propose(), events=events, scorer=score)

    assert scopes == [("0", "0"), ("0", "1"), ("1", "0"), ("1", "1"), ("2", "0"), ("2", "1")]
    notes = [
        (data["candidate_id"], data["example_id"], data["feedback"])
        for kind, data in events
        if kind == PROGRESS_MINIBATCH
    ]
    assert notes[:2] == [("0", "0", "length 1"), ("0", "1", "length 1")]
    assert len(notes) == 6
    logged = [
        (record.run_log["event"], record.run_log["candidate"], record.run_log["case"], record.run_log["fields"])
        for record in caplog.records
        if record.name == meta_mod.logger.name
    ]
    assert logged[:3] == [
        ("case.scored", "0", "0", {"score": 1.0, "total": 2}),
        ("case.scored", "0", "1", {"score": 1.0, "total": 2}),
        ("candidate.scored", "0", None, {"score": 1.0, "total_evals": 2}),
    ]
    assert [event for event, *_ in logged].count("candidate.scored") == 3
    cases = [
        (data["trial"], data["example_id"], data["score"]) for kind, data in events if kind == PROGRESS_CASE_SCORED
    ]
    assert cases == [(0, "0", 1.0), (0, "1", 1.0), (1, "0", 2.0), (1, "1", 2.0), (2, "0", 4.0), (2, "1", 4.0)]


def test_a_scorer_traceback_reaches_the_proposer_as_one_line(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """A scorer error can hold metric source in its traceback; the workspace keeps only its last line.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    traceback = (
        "Traceback (most recent call last):\n"
        '  File "metric.py", line 3, in score\n'
        "    secret_metric_line()\n"
        "ValueError: bad case"
    )

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Fail the first case of the ``ax`` version with a traceback, and score the rest by length.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The score and the side information.
        """
        if loop.read_file(candidate, "a.py") == b"ax" and case == _CASES[0]:
            return None, {"error": traceback}
        return _score(loop, candidate, case)

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    events: list[tuple[str, dict[str, Any]]] = []
    propose = _Propose()

    _run(loop, _tree(trees, "a.py", "a"), propose, events=events, scorer=score)

    results = tmp_path / "loop-1" / "meta_harness" / "logs" / "run" / "results"
    assert json.loads((results / "iter1" / "val.json").read_text())["infos"]["0"] == {"error": "ValueError: bad case"}
    assert all("secret_metric_line" not in path.read_text() for path in results.rglob("*.json"))
    assert all("secret_metric_line" not in task for task in propose.tasks)
    # The server keeps the raw error, so the crashed version still shows no score.
    candidates = [data for kind, data in events if kind == PROGRESS_CANDIDATE]
    assert [(data["candidate_id"], data["score"]) for data in candidates] == [("0", 1.0), ("1", None), ("2", 3.0)]


@pytest.mark.parametrize("bad", [math.inf, math.nan])
def test_a_non_finite_score_sends_no_case_event_and_no_per_case_score(
    bad: float, owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """As in the native runner, a NaN or infinite score is no score: it gets the scored mean and marks the crash.

    The crashed version then shows no score and no per-case scores in the climb view (SKY-751).

    Args:
        bad: The NaN or infinite score.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Score the first case as ``bad``, and the second as 4.

        Args:
            loop: The engine loop.
            candidate: The candidate.
            case: The case.

        Returns:
            The score and no side information.
        """
        del loop, candidate
        return (bad if case == _CASES[0] else 4.0), {}

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    events: list[tuple[str, dict[str, Any]]] = []
    ctx = loop.context(progress_callback=lambda kind, data: events.append((kind, data)))
    adapter = meta_mod._UpstreamServer(loop.server(score, max_evals=20), list(_CASES), ctx)

    mean, info = adapter.evaluate_examples("seed")
    adapter.log_progress(4.0, "seed")

    assert mean == 4.0
    assert info["scores"] == {"0": 4.0, "1": 4.0}
    assert info[native_engines.UNSCORED_CASES_KEY] == ["0"]
    cases = [(data["example_id"], data["score"]) for kind, data in events if kind == PROGRESS_CASE_SCORED]
    assert cases == [("1", 4.0)]
    candidates = [(data["score"], data["per_example"]) for kind, data in events if kind == PROGRESS_CANDIDATE]
    assert candidates == [(None, [])]


def test_a_sweep_with_no_scored_case_lists_every_case_as_unscored(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """As in the native runner, a sweep with no finite score keeps the unscored mean and lists every case.

    The version still shows as a candidate, with no score (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    scores = iter([math.nan, None])
    server = loop.server(lambda _loop, _candidate, _case: (next(scores), {}), max_evals=20)
    events: list[tuple[str, dict[str, Any]]] = []
    ctx = loop.context(progress_callback=lambda kind, data: events.append((kind, data)))
    adapter = meta_mod._UpstreamServer(server, list(_CASES), ctx)

    mean, info = adapter.evaluate_examples("seed")
    adapter.log_progress(mean, "seed")

    assert mean == float("-inf")
    assert info[native_engines.UNSCORED_CASES_KEY] == ["0", "1"]
    candidates = [(data["score"], data["per_example"]) for kind, data in events if kind == PROGRESS_CANDIDATE]
    assert candidates == [(None, [])]


def test_a_full_sweep_logs_its_start_as_the_native_runner_does(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each sweep of every case logs ``candidate.eval.start`` once, with the native payload; a partial one does not.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        caplog: Pytest's log capture.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")
    adapter = meta_mod._UpstreamServer(loop.server(_score, max_evals=20), list(_CASES), loop.context())

    with caplog.at_level(logging.INFO, logger=native_engines.run_log.name):
        adapter.evaluate_examples(seed)
        adapter.evaluate_examples(seed, ["0"])

    starts = [
        (record.getMessage(), record.run_log["candidate"], record.run_log["fields"])
        for record in caplog.records
        if record.name == native_engines.run_log.name and record.run_log["event"] == "candidate.eval.start"
    ]
    assert starts == [("Evaluating candidate 0 on 2 cases", "0", {"cases": 2})]


def test_a_scorer_budget_error_mid_sweep_stops_as_upstream_budget_exhaustion(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """A budget error from the scorer becomes the upstream budget error, so the engine stops on the eval budget.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    server = MagicMock(remaining=10, used=0)
    server.evaluate.side_effect = BudgetExhaustedError("the run budget is spent")
    adapter = meta_mod._UpstreamServer(server, list(_CASES), loop.context())

    with pytest.raises(BudgetExhausted, match="the run budget is spent"):
        adapter.evaluate_examples("seed")


@pytest.mark.parametrize("first", [math.nan, None])
def test_a_best_version_that_crashed_on_one_case_has_no_score(
    first: float | None,
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
) -> None:
    """The seed scores NaN or crashes on one case and no rival comes: neither the result nor the climb scores it.

    Args:
        first: The score of the first case: NaN, or ``None`` with a scorer error.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """

    def score(loop: EngineLoop, candidate: Any, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Score the first case as ``first``, and the second by length.

        Args:
            loop: The engine loop.
            candidate: The version's tree id.
            case: The case.

        Returns:
            The score and the side information.
        """
        if case == _CASES[0]:
            return first, ({} if first is not None else {"error": "ValueError: bad case"})
        return _score(loop, candidate, case)

    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")
    events: list[tuple[str, dict[str, Any]]] = []

    result = _run(loop, seed, _Propose(command="true"), events=events, scorer=score)

    assert (result.best_candidate, result.best_score) == (seed, None)
    assert [data["score"] for kind, data in events if kind == PROGRESS_CANDIDATE] == [None]


def test_a_best_version_with_no_finite_mean_has_no_score(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """The seed scores NaN on every case and no rival comes: the result keeps the seed with no score, not -inf.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = _tree(trees, "a.py", "a")

    result = _run(loop, seed, _Propose(command="true"), scorer=lambda _loop, _candidate, _case: (math.nan, {}))

    assert (result.best_candidate, result.best_score) == (seed, None)


def test_a_report_that_a_repository_session_deletes_does_not_come_back(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """An earlier session's report that is not in the session's tree is deleted from the local reports (SKY-825).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    worker = _worker(loop, trees, tmp_path)
    reports = worker.logs_dir / "reports"
    (reports / "old").mkdir(parents=True)
    (reports / "old" / "iter1.md").write_text("old")
    tree = _store(trees, {f"{_LOGS}/reports/iter2.md": b"new", "a.py": b"a"})

    worker._repo_pull(2, tree, tree, "parent")

    assert sorted(path.relative_to(reports).as_posix() for path in reports.rglob("*") if path.is_file()) == ["iter2.md"]


def test_the_carried_reports_stop_at_the_total_cap_in_sorted_order(
    monkeypatch: pytest.MonkeyPatch,
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
) -> None:
    """A report that does not fit in the bytes left under the total cap stays behind, and a later small one fits.

    Args:
        monkeypatch: Pytest's monkeypatch.
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    monkeypatch.setattr(meta_mod, "_MAX_REPORT_BYTES", 5)
    loop, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    worker = _worker(loop, trees, tmp_path)
    reports = worker.logs_dir / "reports"
    reports.mkdir()
    # A stale local copy of the report that no longer fits must not stay behind.
    (reports / "b.md").write_text("old")
    logs = f"{_LOGS}/reports"
    tree = _store(trees, {f"{logs}/a.md": b"aaa", f"{logs}/b.md": b"bbb", f"{logs}/c.md": b"cc"})

    worker._repo_pull(1, tree, tree, "parent")

    assert {path.name: path.read_bytes() for path in reports.iterdir()} == {"a.md": b"aaa", "c.md": b"cc"}
