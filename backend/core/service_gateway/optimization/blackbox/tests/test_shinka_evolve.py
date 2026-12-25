"""Tests for the ShinkaEvolve engine on the worker engine loop (SKY-724).

A small fake ``shinka`` package stands in for upstream: it scores the
starting program, then asks the model for one new version each generation,
through the same module names the real package uses. The runner child runs
in a real process; the loop uses local boxes and a fake model, so the tests
make no network and no paid call.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import resource
import signal
import stat
import sys
import textwrap
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.engine import Engine

from core.billing.model_gateway import MCP_RELAY_ROUTE_KEY
from core.billing.usage_tags import current_tags
from core.exceptions import ServiceError
from core.i18n import t
from core.models.blackbox import BLACKBOX_HARNESS_CUSTOM, BlackboxProposer
from core.sandbox.trees import TreeRejectedError
from core.service_gateway.optimization.blackbox import sandbox_log, shinka_bundle, shinka_evolve
from core.service_gateway.optimization.blackbox.loop_tools import HarnessProposer
from core.service_gateway.optimization.blackbox.protocol import (
    BudgetExhaustedError,
    EngineContext,
    EvalServer,
    RepoSeed,
    Task,
)
from core.service_gateway.optimization.blackbox.shinka_evolve import ShinkaEvolveEngine
from core.service_gateway.optimization.budget_stop import BudgetReached
from core.storage.step_log_store import StepLogStore
from core.storage.tree_store import TreeStore
from core.worker.actors import User
from core.worker.engine_loop import LoopStoppedError, ModelCallFailedError
from core.worker.tests import test_engine_loop as loop_tests
from core.worker.tests.test_engine_loop import (
    _KINDS,
    _loop,
    _new_generation,
    _scorer,
    _steps,
    _tree,
    _WorkerDiedError,
)

# The engine-loop tests' fixtures: a SQLite run, its step log, its trees and its owner.
engine = loop_tests.engine
owner = loop_tests.owner
step_log = loop_tests.step_log
trees = loop_tests.trees


@pytest.fixture(autouse=True)
def _short_reply_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bound a real child's wait for a reply, so a broken stop fails a test instead of hanging it.

    The engine lets a child wait days for a reply. A regression that leaves the
    worker waiting on such a child would then hang the suite.

    Args:
        monkeypatch: Sets the child's reply wait.
    """
    monkeypatch.setattr(shinka_evolve, "_TIMEOUT_SECONDS", 60.0)


_FAKE_UPSTREAM = {
    "shinka/__init__.py": "",
    "shinka/core/__init__.py": "from .runner import EvolutionConfig, ShinkaEvolveRunner\n",
    "shinka/core/async_runner.py": "",
    "shinka/embed/__init__.py": "",
    "shinka/embed/embedding.py": "",
    "shinka/llm/__init__.py": "",
    "shinka/llm/query.py": "",
    "shinka/llm/llm.py": """
        def query(*args, **kwargs):
            raise AssertionError("The runner must replace upstream's model call.")


        async def query_async(*args, **kwargs):
            raise AssertionError("The runner must replace upstream's model call.")
    """,
    "shinka/llm/providers.py": """
        class QueryResult:
            def __init__(self, **fields):
                self.__dict__.update(fields)
    """,
    "shinka/database.py": """
        class DatabaseConfig:
            def __init__(self, **fields):
                self.__dict__.update(fields)
    """,
    "shinka/edit.py": "def summarize_diff(*args, **kwargs):\n    return {}\n",
    "shinka/launch.py": """
        class LocalJobConfig:
            def __init__(self, python_executable, time=None):
                self.python_executable = python_executable
                self.time = time
    """,
    "shinka/prompts.py": "FULL_SYS_FORMATS = {}\nFIX_SYS_FORMAT = ''\n",
    "shinka/core/runner.py": '''
        import asyncio
        import json
        import os
        import random
        import sqlite3
        import subprocess
        import sys
        import threading
        import types
        import uuid
        from pathlib import Path
        from urllib.parse import parse_qsl, urlparse

        START = "<!-- EVOLVE-BLOCK-START -->\\n"
        END = "\\n<!-- EVOLVE-BLOCK-END -->"
        # The generation at which upstream fails, or None for a run that ends normally.
        FAIL_AFTER = None
        # Whether upstream leaves results larger than the runner's artifact archive limit.
        BIG_RESULTS = False
        # Whether a thread prints Rich-like rows to stdout while the runner sends each request.
        NOISY = False


        class EvolutionConfig:
            def __init__(self, **fields):
                self.__dict__.update(fields)


        class ShinkaEvolveRunner:
            """Score the start, then one model-written version per generation, one at a time."""

            def __init__(self, evo_config, job_config, db_config, init_program_str, evaluate_str, **runner):
                # Upstream 0.0.7 refuses a local model whose api_key_env variable is unset.
                models = list(evo_config.llm_models)
                if evo_config.meta_rec_interval and evo_config.meta_llm_models:
                    models += evo_config.meta_llm_models
                for model in models:
                    for key, value in parse_qsl(urlparse(model.split("@", 1)[1]).query):
                        if key == "api_key_env" and not os.getenv(value, "").strip():
                            raise ValueError(f"The model {model} needs the unset variable {value}.")
                self.evo = evo_config
                model = evo_config.llm_models[0]
                self.llm = types.SimpleNamespace(get_kwargs=lambda **kwargs: {"model_name": model})
                self.prompt_sampler = types.SimpleNamespace(task_sys_msg=evo_config.task_sys_msg, sample=self._sample)
                self.python = job_config.python_executable
                self.db_path = db_config.db_path
                self.init_program = init_program_str
                self.evaluate_str = evaluate_str
                self.results_dir = Path(evo_config.results_dir)
                self.running_jobs = []
                self.failed_jobs_for_retry = {}
                self.bursts = threading.Semaphore(0)

            def _sample(self, parent, **kwargs):
                text = parent.code.split(START)[1].split(END)[0]
                # Upstream's prompts carry random draws and program ids, so a
                # replay matches its log only when the runner seeds them.
                return f"{self.evo.task_sys_msg} {random.random()} {uuid.uuid4()}", f"improve {text}", "full"

            def _get_completed_job_work_count(self):
                return 0

            def _has_background_side_effect_work(self):
                return False

            async def _run_patch_async(self, *args, **kwargs):
                raise AssertionError("The runner must replace upstream's patch step.")

            async def _generate_proposal_async(self, generation, task_id):
                self.bursts.release()
                parent = types.SimpleNamespace(code=self.best[1])
                _, _, success = await self._run_patch_async(parent, [], [], generation)
                if not success:
                    raise RuntimeError("the patch step wrote no version")
                return (self.results_dir / f"gen_{generation}" / "main.md").read_text()

            def run(self):
                def noise():
                    # Upstream prints Rich tables from its own threads, one write per
                    # row, while the runner sends a request; each burst is bounded.
                    while self.bursts.acquire():
                        for _ in range(3000):
                            sys.stdout.write("| " + "-" * 120 + " |\\n")

                if NOISY:
                    # Frequent thread switches, so a print can land inside a frame.
                    sys.setswitchinterval(1e-6)
                    threading.Thread(target=noise, daemon=True).start()
                asyncio.run(self._run())

            async def _run(self):
                (self.results_dir / "evaluate.py").write_text(self.evaluate_str)
                if BIG_RESULTS:
                    # A sparse file: past the 64 MiB limit by its size, with no disk use.
                    with (self.results_dir / "big.bin").open("wb") as big:
                        big.truncate(64 * 1024 * 1024 + 1)
                db = sqlite3.connect(self.db_path)
                db.execute("CREATE TABLE programs (id TEXT, generation INTEGER, parent_id TEXT)")
                db.commit()
                self.best = (None, self.init_program, float("-inf"))
                for generation in range(self.evo.num_generations):
                    if generation == FAIL_AFTER:
                        raise RuntimeError("upstream broke")
                    program = self.init_program
                    if generation:
                        program = await self._generate_proposal_async(generation, f"task-{generation}")
                    score = self._evaluate(generation, program)
                    program_id = str(uuid.uuid4())
                    db.execute("INSERT INTO programs VALUES (?, ?, ?)", (program_id, generation, self.best[0]))
                    db.commit()
                    if score > self.best[2]:
                        self.best = (program_id, program, score)

            def _evaluate(self, generation, program):
                folder = self.results_dir / f"gen_{generation}"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "main.md").write_text(program)
                self.bursts.release()
                subprocess.run(
                    [self.python, str(self.results_dir / "evaluate.py"),
                     "--program_path", str(folder / "main.md"), "--results_dir", str(folder / "results")],
                    check=True,
                )
                metrics = json.loads((folder / "results" / "metrics.json").read_text())
                return metrics.get("combined_score", float("-inf"))
    ''',
}


def _fake_python(tmp_path: Path, fail_after: int | None = None, big_results: bool = False, noisy: bool = False) -> str:
    """Write the fake upstream package and an interpreter wrapper that imports it.

    Args:
        tmp_path: Pytest's temporary folder.
        fail_after: The generation at which the fake upstream fails, or None for no failure.
        big_results: Whether the fake upstream leaves results larger than the artifact archive limit.
        noisy: Whether the fake upstream prints rows to stdout from another thread during each request.

    Returns:
        The wrapper's path: the engine's ``shinka-evolve`` interpreter.
    """
    root = tmp_path / "fake-upstream"
    for name, text in _FAKE_UPSTREAM.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = (
            textwrap.dedent(text)
            .lstrip()
            .replace("FAIL_AFTER = None", f"FAIL_AFTER = {fail_after}")
            .replace("BIG_RESULTS = False", f"BIG_RESULTS = {big_results}")
            .replace("NOISY = False", f"NOISY = {noisy}")
        )
        path.write_text(text, encoding="utf-8")
    python = tmp_path / "shinka-python"
    python.write_text(f'#!/bin/sh\nPYTHONPATH={root} exec {sys.executable} "$@"\n', encoding="utf-8")
    python.chmod(python.stat().st_mode | stat.S_IXUSR)
    return str(python)


_START = "<!-- EVOLVE-BLOCK-START -->\n"
_END = "\n<!-- EVOLVE-BLOCK-END -->"


class _FakeHarnessStep:
    """Stand in for the run's harness step: ask the loop's model for the block's new text, and write it back.

    The real step runs a coding agent in a box (SKY-1090). This fake keeps one model step per new version, so
    the loop's step kinds and the resume tests stay as they were. It sums each session's model spend, as
    ``HarnessProposer.cost_usd`` does.
    """

    def __init__(self) -> None:
        """Start with no spend."""
        self.cents: dict[str | None, Decimal] = {}

    def __call__(self, ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Write the model's new block text into the parent's ``program.md``.

        Args:
            ctx: The engine's context.
            task_text: ShinkaEvolve's task for the step.
            tree: The parent's tree.
            session: The engine's label for the step; the spend is summed by it.

        Returns:
            The tree with the new ``program.md``.
        """
        assert ctx.read_file is not None
        assert ctx.call_model is not None
        assert ctx.put_files is not None
        program = (ctx.read_file(tree, "program.md") or b"").decode()
        block = program.split(_START)[1].split(_END)[0]
        reply = ctx.call_model(
            [{"role": "system", "content": task_text}, {"role": "user", "content": f"improve {block}"}], None
        )
        self.cents[session] = self.cents.get(session, Decimal(0)) + reply.cost_cents
        # The fake model echoes the end of the printed message list; keep only the word.
        text = reply.text.replace("'}]", "")
        return ctx.put_files(
            {"program.md": program.replace(_START + block + _END, _START + text + _END).encode()}, tree
        )

    def cost_usd(self, session: str | None = None) -> float:
        """Return the model spend of one session's steps.

        Args:
            session: The steps' label.

        Returns:
            The spend in US dollars.
        """
        return float(self.cents.get(session, Decimal(0)) / 100)


def _harness(ctx: EngineContext) -> EngineContext:
    """Give a loop context a fake harness step as its proposer.

    Args:
        ctx: The loop context.

    Returns:
        The context, whose ``ctx.propose`` runs a new :class:`_FakeHarnessStep`.
    """
    return replace(ctx, proposer=cast(Any, _FakeHarnessStep()))


def test_each_upstream_model_reply_and_scorer_command_is_one_loop_step(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Run upstream in the child: the loop's model answers each call, and the loop's boxes score each version.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, model, boxes = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    scorer = _scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len"))

    result = ShinkaEvolveEngine(_fake_python(tmp_path)).run(
        Task("seed"), loop.server(scorer, max_evals=10), _harness(loop.context(max_iterations=2))
    )

    assert (result.best_candidate, result.best_score, result.total_evals) == ("seedxx", 6.0, 3)
    # The fake harness step makes one model call of one cent for each new version (SKY-1095).
    assert result.metadata["model_cost_cents"] == "2.00"
    assert [prompt.rsplit("'content': ", 1)[-1] for prompt in model.prompts] == [
        "'improve seed'}]",
        "'improve seedx'}]",
    ]
    assert all("'role': 'system'" in prompt for prompt in model.prompts)
    assert boxes.opened == 6
    assert not any(boxes.open.values())
    assert [kind for _, kind, _ in _steps(engine)] == _KINDS


def test_upstream_stdout_output_from_another_thread_cannot_break_a_frame(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep every request and progress frame whole while upstream prints large blocks to stdout.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Records unparsed frames.
    """
    broken: list[str] = []
    monkeypatch.setattr(sandbox_log, "stream_line", lambda line, **kwargs: broken.append(line))
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    scorer = _scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len"))

    result = ShinkaEvolveEngine(_fake_python(tmp_path, noisy=True)).run(
        Task("seed"), loop.server(scorer, max_evals=10), _harness(loop.context(max_iterations=2))
    )

    assert (result.best_candidate, result.best_score, result.total_evals) == ("seedxx", 6.0, 3)
    # A progress or log frame the worker cannot parse goes to ``stream_line``.
    assert broken == []
    assert [kind for _, kind, _ in _steps(engine)] == _KINDS
    # Upstream's output goes to the stderr log, not into the frames.
    assert "| ---" in (Path(result.metadata["native_artifacts_dir"]) / "stderr.log").read_text(encoding="utf-8")


def test_a_run_killed_in_a_model_call_resumes_from_its_last_committed_step(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Kill the worker in the second model call, then resume: upstream replays, and only new steps run.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    seed_tree, metric_tree = _tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len")
    python = _fake_python(tmp_path)
    first, first_model, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1, die_at=1)
    with pytest.raises(_WorkerDiedError):
        ShinkaEvolveEngine(python).run(
            Task("seed"),
            first.server(_scorer(seed_tree, metric_tree), max_evals=10),
            _harness(first.context(max_iterations=2)),
        )
    assert len(first_model.prompts) == 1
    assert len(_steps(engine)) == 5

    _new_generation(engine)
    loop, model, boxes = _loop(owner, engine, step_log, trees, tmp_path, generation=2)
    result = ShinkaEvolveEngine(python).run(
        Task("seed"),
        loop.server(_scorer(seed_tree, metric_tree), max_evals=10),
        _harness(loop.context(max_iterations=2)),
    )

    assert (result.best_candidate, result.best_score) == ("seedxx", 6.0)
    # The committed reply comes back from the log; only the call that never committed runs again.
    assert [prompt.rsplit("'content': ", 1)[-1] for prompt in model.prompts] == ["'improve seedx'}]"]
    assert boxes.opened == 2
    steps = _steps(engine)
    assert [kind for _, kind, _ in steps] == _KINDS
    assert [generation for _, _, generation in steps] == [1] * 5 + [2] * 3


def test_novelty_rejection_runs_on_the_engine_loop(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
) -> None:
    """Run novelty rejection on the loop, with no refusal and no sandbox fallback (SKY-830).

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    options = SimpleNamespace(
        shinka={"novelty": True},
        budget_route=None,
        repo=None,
        shinka_models=None,
        model="m",
        proposer=BlackboxProposer(),
        reasoning_effort=None,
    )
    scorer = _scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len"))

    result = ShinkaEvolveEngine(_fake_python(tmp_path)).run(
        Task("seed"),
        loop.server(scorer, max_evals=10),
        _harness(loop.context(max_iterations=2, native_options=options)),
    )

    assert (result.best_candidate, result.best_score) == ("seedxx", 6.0)
    assert [kind for _, kind, _ in _steps(engine)] == _KINDS


@pytest.mark.parametrize(
    ("route", "repo"),
    [({MCP_RELAY_ROUTE_KEY: {"servers": ["docs"]}}, None), (None, {"proposer_mcp": [{"name": "docs"}]})],
)
def test_proposer_mcp_servers_are_refused_before_any_step(
    route: dict[str, object] | None, repo: dict[str, object] | None, tmp_path: Path
) -> None:
    """Refuse ``[proposer] mcp`` servers before the seed is scored: a harness step cannot load them (SKY-1095).

    Args:
        route: The run's budget route.
        repo: The run's repository options.
        tmp_path: Pytest's temporary folder.
    """
    calls: list[object] = []
    ctx = EngineContext(
        reflection_lm=calls.append,
        run_dir=str(tmp_path),
        call_model=lambda prompt, tools: calls.append(prompt),  # type: ignore[arg-type,return-value]
        native_options=SimpleNamespace(  # type: ignore[arg-type]
            shinka={}, budget_route=route, repo=repo, proposer=BlackboxProposer(), reasoning_effort=None
        ),
        repo_seed=RepoSeed("tree", hidden_hashes={}),
    )

    with pytest.raises(ServiceError, match=r"pi proposer harness .* cannot load the \[proposer\] mcp servers"):
        ShinkaEvolveEngine(_fake_python(tmp_path)).run(
            Task("seed"), EvalServer(lambda candidate, case: (calls.append(candidate), (1.0, {}))[1], max_evals=5), ctx
        )
    assert calls == []
    assert not (tmp_path / "shinka_evolve").exists()


@pytest.mark.parametrize(
    ("route", "proposer", "message"),
    [
        ({MCP_RELAY_ROUTE_KEY: {"services": ["db"]}}, BlackboxProposer(), "cannot apply these settings: services"),
        (None, BlackboxProposer(install_command="npm ci"), "cannot apply these settings: install_command"),
    ],
)
def test_a_proposer_setting_that_the_harness_step_does_not_run_is_refused_before_any_step(
    route: dict[str, object] | None, proposer: BlackboxProposer, message: str, tmp_path: Path
) -> None:
    """Refuse a proposer setting that the harness step drops before the seed is scored, as the other engines do.

    Args:
        route: The run's budget route.
        proposer: The run's proposer settings.
        message: A part of the refusal.
        tmp_path: Pytest's temporary folder.
    """
    calls: list[object] = []
    ctx = EngineContext(
        reflection_lm=calls.append,
        run_dir=str(tmp_path),
        call_model=lambda prompt, tools: calls.append(prompt),  # type: ignore[arg-type,return-value]
        native_options=SimpleNamespace(  # type: ignore[arg-type]
            shinka={}, budget_route=route, repo={}, proposer=proposer, reasoning_effort=None
        ),
        repo_seed=RepoSeed("tree", hidden_hashes={}),
    )

    with pytest.raises(ServiceError, match=f"^ShinkaEvolve runs its proposer as one harness step, .*{message}"):
        ShinkaEvolveEngine(_fake_python(tmp_path)).run(
            Task("seed"), EvalServer(lambda candidate, case: (calls.append(candidate), (1.0, {}))[1], max_evals=5), ctx
        )
    assert calls == []
    assert not (tmp_path / "shinka_evolve").exists()


@pytest.mark.parametrize(
    ("seed_hidden", "error"),
    [({"h1": "file"}, BudgetExhaustedError), ({"h2": "file"}, ServiceError), ({}, ServiceError), (None, ServiceError)],
)
def test_the_repository_options_must_hide_the_same_paths_as_the_runs_repository_seed(
    seed_hidden: dict[str, str] | None, error: type[Exception], tmp_path: Path
) -> None:
    """Refuse options whose hidden paths differ from the seed's, which the loop checks against its own (SKY-719).

    With the same hidden paths, the run goes on to its next check: here, an empty evaluation budget.
    Options with no repository seed have nothing to check against, so the run refuses them too.

    Args:
        seed_hidden: The repository seed's hidden path hashes, or None for a run with no repository seed.
        error: The error the run raises.
        tmp_path: Pytest's temporary folder.
    """
    repo = {"chunks": [], "editable_paths": [], "readonly_paths": [], "hidden_hashes": {"h1": "file"}}
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        call_model=lambda messages, tools: None,  # type: ignore[arg-type,return-value]
        native_options=cast(
            Any,
            SimpleNamespace(
                shinka={}, budget_route=None, repo=repo, proposer=BlackboxProposer(), reasoning_effort=None
            ),
        ),
        repo_seed=None if seed_hidden is None else RepoSeed("tree", hidden_hashes=seed_hidden),
    )

    with pytest.raises(error):
        ShinkaEvolveEngine(_fake_python(tmp_path)).run(
            Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=0), ctx
        )
    assert not (tmp_path / "shinka_evolve").exists()


def test_with_no_engine_loop_context_the_run_is_refused(tmp_path: Path) -> None:
    """Refuse a run with no loop context: no sandbox runtime runs the engine (SKY-728).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=5)
    ctx = EngineContext(reflection_lm=lambda prompt: "", run_dir=str(tmp_path))

    with pytest.raises(ServiceError, match="only on the worker engine loop"):
        ShinkaEvolveEngine(_fake_python(tmp_path)).run(Task("seed"), server, ctx)
    assert not (tmp_path / "shinka_evolve").exists()


def test_a_budget_stop_carries_the_best_version_scored_so_far(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Stop the run in the last version's evaluation, and keep an earlier scored version as the stop's result.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    checks: list[None] = []

    def check_budget() -> None:
        """Stop the run at the first check of the third version's evaluation.

        Raises:
            BudgetReached: At the seventh check.
        """
        checks.append(None)
        if len(checks) == 7:
            raise BudgetReached

    with pytest.raises(BudgetReached) as stopped:
        ShinkaEvolveEngine(_fake_python(tmp_path)).run(
            Task("seed"),
            loop.server(_scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len")), max_evals=10),
            _harness(loop.context(max_iterations=2, check_budget=check_budget)),
        )

    result = stopped.value.result
    assert (result.best_candidate, result.best_score) == ("seedx", 5.0)
    # The fake harness step makes one model call of one cent for each new version (SKY-1095).
    assert result.metadata["model_cost_cents"] == "2.00"
    assert stopped.value.evidence == {
        "selection_scope": "validation",
        "final_evaluation_completed": False,
        "final_evaluation_reason": "budget_reached",
    }


def _seven_checks_then(error: BaseException) -> Callable[[], None]:
    """Return a budget check that raises at its seventh call: the first check of the third version's evaluation.

    Each new version adds a check before its harness step and one in the step's model call (SKY-1095).

    Args:
        error: The error the check raises.

    Returns:
        The budget check.
    """
    checks: list[None] = []

    def check_budget() -> None:
        """Count the check, and raise at the seventh.

        Raises:
            Exception: ``error``, at the seventh check.
        """
        checks.append(None)
        if len(checks) == 7:
            raise error

    return check_budget


def test_a_budget_stop_reports_the_runs_evaluations_not_those_when_the_best_was_found(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Report two evaluations when the stop comes after the second version, though the first version is the best.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    by_length = _scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len"))

    def shortest(step_loop: object, candidate: object, case: object) -> tuple[float | None, dict[str, object]]:
        """Score a shorter version higher, so the seed stays the best version.

        Args:
            step_loop: The engine loop.
            candidate: The version.
            case: Not used.

        Returns:
            The negative length and no side information.
        """
        score, info = by_length(step_loop, candidate, case)
        return -score, info

    with pytest.raises(BudgetReached) as stopped:
        ShinkaEvolveEngine(_fake_python(tmp_path)).run(
            Task("seed"),
            loop.server(shortest, max_evals=10),
            _harness(loop.context(max_iterations=2, check_budget=_seven_checks_then(BudgetReached()))),
        )

    result = stopped.value.result
    assert (result.best_candidate, result.best_score, result.total_evals) == ("seed", -4.0, 2)


def test_the_scorer_cap_mid_run_returns_the_best_version_scored_so_far(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """End the run with the best scored version when the parent's scorer cap stops the third evaluation.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)

    result = ShinkaEvolveEngine(_fake_python(tmp_path)).run(
        Task("seed"),
        loop.server(_scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len")), max_evals=10),
        _harness(loop.context(max_iterations=2, check_budget=_seven_checks_then(BudgetExhaustedError("cap")))),
    )

    assert (result.best_candidate, result.best_score, result.total_evals) == ("seedx", 5.0, 2)
    # The fake harness step makes one model call of one cent for each new version (SKY-1095).
    assert result.metadata["model_cost_cents"] == "2.00"


def test_a_run_starts_in_an_empty_child_folder(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Delete the files a previous try left in the child's folder, so upstream starts from scratch.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    stale = tmp_path / "loop-1" / shinka_evolve._WORKDIR / "stale.txt"
    stale.parent.mkdir(parents=True)
    stale.write_text("from the last try")

    result = ShinkaEvolveEngine(_fake_python(tmp_path)).run(
        Task("seed"),
        loop.server(_scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len")), max_evals=10),
        _harness(loop.context(max_iterations=2)),
    )

    assert result.best_candidate == "seedxx"
    assert not stale.exists()


def test_a_child_that_fails_after_a_scored_version_returns_that_version(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Return the version scored before upstream failed, as the sandbox path does, from a child that exits non-zero.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)

    result = ShinkaEvolveEngine(_fake_python(tmp_path, fail_after=1)).run(
        Task("seed"),
        loop.server(_scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len")), max_evals=10),
        _harness(loop.context(max_iterations=2)),
    )

    assert (result.best_candidate, result.best_score, result.total_evals) == ("seed", 4.0, 1)
    assert "upstream broke" in (tmp_path / "loop-1" / "shinka_evolve" / "native_result.json").read_text()


def test_on_the_engine_loop_results_past_the_archive_limit_do_not_fail_the_run(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Skip the artifact archive on the engine loop, where nothing reads it, so large results keep the run's result.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)

    result = ShinkaEvolveEngine(_fake_python(tmp_path, big_results=True)).run(
        Task("seed"),
        loop.server(_scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len")), max_evals=10),
        _harness(loop.context(max_iterations=2)),
    )

    workdir = tmp_path / "loop-1" / "shinka_evolve"
    assert (result.best_candidate, result.best_score) == ("seedxx", 6.0)
    assert "error" not in json.loads((workdir / "native_result.json").read_text())
    assert not (workdir / "native_artifacts.tar.gz.b64").exists()


def test_a_child_that_fails_before_any_scored_version_fails_the_run(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Fail the run when upstream fails before it scores a version: a version with no score is never the best.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)

    with pytest.raises(ServiceError, match="upstream broke"):
        ShinkaEvolveEngine(_fake_python(tmp_path, fail_after=0)).run(
            Task("seed"),
            loop.server(_scorer(_tree(trees, "README", "seed"), _tree(trees, "metric.txt", "len")), max_evals=10),
            _harness(loop.context(max_iterations=2)),
        )


def test_a_worker_without_the_shinka_interpreter_fails_the_loop_run_with_a_clear_error(tmp_path: Path) -> None:
    """Fail a loop run when the worker image holds no ``shinka-evolve`` interpreter, with no sandbox run (SKY-830).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    calls: list[object] = []
    server = EvalServer(lambda candidate, case: (calls.append(candidate), (1.0, {}))[1], max_evals=5)
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        call_model=lambda messages, tools: calls.append(messages),  # type: ignore[arg-type,return-value]
        native_options=SimpleNamespace(  # type: ignore[arg-type]
            shinka={}, budget_route=None, repo=None
        ),
    )

    with pytest.raises(ServiceError) as raised:
        ShinkaEvolveEngine(str(tmp_path / "missing" / "python")).run(Task("seed"), server, ctx)

    assert str(raised.value) == t("blackbox.shinka_interpreter_missing")
    assert str(raised.value) != "blackbox.shinka_interpreter_missing"
    assert calls == []
    assert not (tmp_path / "shinka_evolve").exists()


def _requests(
    tmp_path: Path, scorer: object, call_model: Callable[..., object] | None = None
) -> shinka_evolve._Requests:
    """Build the engine's request handler around a plain eval server.

    Args:
        tmp_path: Pytest's temporary folder.
        scorer: The eval server's scorer.
        call_model: The loop's model call, or None for a run that makes none.

    Returns:
        A handler for the nonce ``n``.
    """
    task = Task("seed", cases=[{"input": "a"}])
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        call_model=call_model,  # type: ignore[arg-type]
    )
    return shinka_evolve._Requests(task, EvalServer(scorer, max_evals=5), ctx, "n")


def test_a_broken_log_or_progress_line_stays_as_plain_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a log or progress frame the engine cannot read as plain output, and fail the run on a broken request.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Records the plain output lines.
    """
    plain: list[str] = []
    monkeypatch.setattr(sandbox_log, "stream_line", lambda line, **kwargs: plain.append(line))
    requests = _requests(tmp_path, lambda candidate, case: (1.0, {}))
    replies = io.StringIO()

    requests.line("APP_NATIVE_LOG n {broken", replies)
    requests.line("APP_NATIVE_PROGRESS n [1", replies)
    requests.line("APP_NATIVE_PROGRESS n 3", replies)

    assert plain == ["{broken", "[1", "3"]
    assert replies.getvalue() == ""
    for body in ("{broken", "[1]"):
        with pytest.raises(ServiceError, match="malformed request"):
            requests.line(f"APP_NATIVE_RPC n {body}", replies)


def test_a_scorer_runs_inside_the_version_and_case_labels(tmp_path: Path) -> None:
    """Label the scorer's run-log events and model calls with the version and case it scores.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    seen: list[tuple[object, object]] = []

    def scorer(candidate: object, case: object) -> tuple[float, dict[str, object]]:
        """Record the log scope and the usage tags the scorer runs in.

        Args:
            candidate: The version.
            case: The case.

        Returns:
            A score with no side information.
        """
        seen.append((sandbox_log._scope.get(), current_tags()))
        return 1.0, {}

    requests = _requests(tmp_path, scorer)
    replies = io.StringIO()

    requests.line(
        'APP_NATIVE_RPC n {"id": "0", "kind": "evaluate", "candidate": "seed", '
        '"example": {"id": 0}, "candidate_id": 3}',
        replies,
    )

    scope, tags = seen[0]
    assert (scope["candidate"], scope["case"]) == ("3", "0")
    assert (tags["candidate"], tags["case"]) == ("3", "0")
    assert '"score": 1.0' in replies.getvalue()


def test_a_reply_that_json_cannot_encode_goes_back_as_an_error(tmp_path: Path) -> None:
    """Send an error reply when the score cannot be encoded, so the child stops instead of the worker crashing.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    requests = _requests(tmp_path, lambda candidate, case: (float("nan"), {}))
    replies = io.StringIO()

    sent = requests.line(
        'APP_NATIVE_RPC n {"id": "0", "kind": "evaluate", "candidate": "seed", '
        '"example": {"id": 0}, "candidate_id": 3}',
        replies,
    )

    assert sent is True
    assert json.loads(replies.getvalue()) == {"id": "0", "error": "The worker returned an invalid reply."}


def _model_request(request_id: str) -> str:
    """Frame one model request line of the child, for the nonce ``n``.

    Args:
        request_id: The request's id.

    Returns:
        The framed line.
    """
    return "APP_NATIVE_RPC n " + json.dumps(
        {"id": request_id, "kind": "model", "messages": [{"role": "user", "content": "improve"}]}
    )


def test_the_runs_model_cost_adds_the_spend_of_its_harness_steps(tmp_path: Path) -> None:
    """Report the harness steps' model spend in the run's model cost, beside the engine's own calls (SKY-1095).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    sessions: list[str | None] = []

    def cost_usd(session: str | None = None) -> float:
        """Return 4 cents for the engine's steps.

        Args:
            session: The steps' label.

        Returns:
            The spend in US dollars.
        """
        sessions.append(session)
        return 0.04

    requests = _requests(
        tmp_path,
        lambda candidate, case: (1.0, {}),
        lambda messages, tools: SimpleNamespace(text="ok", cost_cents=Decimal(5)),
    )
    requests.ctx = replace(requests.ctx, proposer=cast(Any, SimpleNamespace(cost_usd=cost_usd)))

    requests.line(_model_request("1"), io.StringIO())

    assert requests.model_cost_cents() == Decimal(9)
    assert sessions == ["shinka_evolve"]


def test_a_failed_model_call_adds_its_billed_cost_to_the_runs_model_cost(tmp_path: Path) -> None:
    """Count the cost of a failed call that the provider billed, as its committed step keeps it on a replay.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    calls: list[None] = []

    def call_model(messages: object, tools: object) -> SimpleNamespace:
        """Fail the first call with a billed cost, and answer the second.

        Args:
            messages: The chat messages.
            tools: Not used.

        Returns:
            The reply of the second call.

        Raises:
            ModelCallFailedError: At the first call, with a cost of 3 cents.
        """
        calls.append(None)
        if len(calls) == 1:
            raise ModelCallFailedError("TimeoutError", cost_cents=Decimal(3))
        return SimpleNamespace(text="ok", cost_cents=Decimal(2))

    requests = _requests(tmp_path, lambda candidate, case: (1.0, {}), call_model)
    replies = io.StringIO()

    requests.line(_model_request("1"), replies)
    requests.line(_model_request("2"), replies)

    assert [json.loads(line) for line in replies.getvalue().splitlines()] == [
        {"id": "1", "error": "ModelCallFailedError"},
        {"id": "2", "text": "ok"},
    ]
    requests.best = {"candidate": "seed", "score": 1.0}
    assert requests.best_so_far(tmp_path).metadata["model_cost_cents"] == "5"


def test_an_error_of_the_model_call_that_is_not_a_failed_call_ends_the_run(tmp_path: Path) -> None:
    """Raise an error of the loop itself to the run, and do not send it to upstream as a failed call.

    Args:
        tmp_path: Pytest's temporary folder.
    """

    def call_model(messages: object, tools: object) -> SimpleNamespace:
        """Fail as a broken loop does.

        Args:
            messages: The chat messages.
            tools: Not used.

        Raises:
            TypeError: Always.
        """
        raise TypeError("the loop broke")

    requests = _requests(tmp_path, lambda candidate, case: (1.0, {}), call_model)
    replies = io.StringIO()

    with pytest.raises(TypeError, match="the loop broke"):
        requests.line(_model_request("1"), replies)
    assert replies.getvalue() == ""


def _scored_requests(tmp_path: Path) -> shinka_evolve._Requests:
    """Build a request handler whose eval server scored ``good`` at 2 and gave ``bad`` a metric error.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The handler.
    """
    requests = _requests(tmp_path, lambda candidate, case: (None, {}) if candidate == "bad" else (2.0, {}))
    for candidate in ("bad", "good"):
        requests._evaluate({"candidate": candidate, "example": {"id": 0}})
    return requests


def _report(requests: shinka_evolve._Requests, candidate: str, score: float, candidate_id: int) -> None:
    """Send the progress line of one scored version, as the child reports it.

    Args:
        requests: The request handler.
        candidate: The version.
        score: The score the child reports.
        candidate_id: The version's id.
    """
    event = {"event": "candidate", "candidate_id": candidate_id, "candidate": candidate, "score": score}
    requests.line("APP_NATIVE_PROGRESS n " + json.dumps(event), io.StringIO())


def _write_result(workdir: Path, document: dict[str, object] | None) -> None:
    """Write the child's folder with its result document and an empty error log.

    Args:
        workdir: The child's folder.
        document: The result document, or None for a child that wrote none.
    """
    workdir.mkdir()
    (workdir / "stderr.log").write_text("")
    if document is not None:
        (workdir / "native_result.json").write_text(json.dumps(document))


def test_a_reported_version_with_a_metric_error_has_no_score(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Show a version with a crashed case with no score, and never keep it as the best version (SKY-350).

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Records the shown versions.
    """
    shown: list[object] = []
    monkeypatch.setattr(shinka_evolve, "emit_candidate", lambda callback, **fields: shown.append(fields["score"]))
    requests = _scored_requests(tmp_path)

    _report(requests, "bad", 3.0, 1)

    assert shown == [None]
    assert requests.best is None


def test_an_incumbent_with_a_metric_error_is_not_the_result(tmp_path: Path) -> None:
    """Fail the run when upstream failed and its only incumbent hit a metric error.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    workdir = tmp_path / "child"
    incumbent = {"best_candidate": "bad", "best_score": 3.0, "total_evals": 2}
    _write_result(workdir, {"error": "upstream broke", "interrupted_incumbent": incumbent})

    with pytest.raises(ServiceError, match="upstream broke"):
        ShinkaEvolveEngine._result(workdir, 1, _scored_requests(tmp_path))


@pytest.mark.parametrize(
    "document",
    [
        {
            "error": "upstream broke",
            "interrupted_incumbent": {"best_candidate": "bad", "best_score": 3.0, "total_evals": 2},
        },
        None,
    ],
    ids=["incumbent-with-a-metric-error", "no-result-file"],
)
def test_with_no_valid_result_the_run_keeps_the_best_reported_version(
    document: dict[str, object] | None, tmp_path: Path
) -> None:
    """Return the best version the child reported when its result holds no valid version, or it wrote none.

    Args:
        document: The child's result document, or None for a killed child that wrote none.
        tmp_path: Pytest's temporary folder.
    """
    workdir = tmp_path / "child"
    _write_result(workdir, document)
    requests = _scored_requests(tmp_path)
    _report(requests, "good", 2.0, 1)

    result = ShinkaEvolveEngine._result(workdir, 1 if document else -9, requests)

    assert (result.best_candidate, result.best_score) == ("good", 2.0)


def _scripted_child(tmp_path: Path, body: str) -> str:
    """Write an interpreter wrapper whose child runs ``body`` in place of the runner.

    The body sees ``nonce``, read from the engine's input document, and the
    ``emit`` function that writes one framed line.

    Args:
        tmp_path: Pytest's temporary folder.
        body: The child's Python code.

    Returns:
        The wrapper's path: the engine's ``shinka-evolve`` interpreter.
    """
    script = tmp_path / "child.py"
    head = """
        import json
        import subprocess
        import sys
        import time

        nonce = json.load(open(sys.argv[1]))["nonce"]


        def emit(prefix, payload):
            print(f"{prefix}{nonce} {json.dumps(payload)}", flush=True)
    """
    script.write_text(textwrap.dedent(head) + textwrap.dedent(body), encoding="utf-8")
    python = tmp_path / "shinka-python"
    # The engine starts ``-c <limit program> <limits> <runner> <input>``. The
    # limit program still runs, and then starts the script in the runner's place.
    python.write_text(f'#!/bin/sh\nexec {sys.executable} "$1" "$2" "$3" {script} "$5"\n', encoding="utf-8")
    python.chmod(python.stat().st_mode | stat.S_IXUSR)
    return str(python)


def _stopping_request(error: BaseException) -> Callable[[shinka_evolve._Requests, dict[str, object]], None]:
    """Return a request handler that stops the run at the child's first request.

    Args:
        error: The stop the handler raises.

    Returns:
        The handler, in place of ``_Requests._request``.
    """

    def stop(self: shinka_evolve._Requests, request: dict[str, object]) -> None:
        """Stop the run.

        Args:
            self: The request handler.
            request: The child's request, ignored.

        Raises:
            BaseException: ``error``, always.
        """
        raise error

    return stop


def _context(tmp_path: Path) -> EngineContext:
    """Build an engine-loop context whose model is never called.

    Args:
        tmp_path: Pytest's temporary folder, the run folder.

    Returns:
        The context.
    """
    return EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        call_model=lambda *args: None,  # type: ignore[arg-type]
    )


def test_a_stopped_run_also_kills_the_evaluation_jobs_its_child_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill the child's evaluation job too when the loop stops the run, so it cannot outlive the run.

    Upstream starts ``evaluate.py`` as a child of the runner. Left alive, it
    polls for days and writes into the folder a resume starts again.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Stops the run at the child's first request.
    """
    job_pid = tmp_path / "job.pid"
    python = _scripted_child(
        tmp_path,
        f"""
        job = subprocess.Popen(
            # Finite, so a job the stop misses fails the test instead of hanging it.
            [sys.executable, "-c", "import time; time.sleep(20)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        open({str(job_pid)!r}, "w").write(str(job.pid))
        emit("APP_NATIVE_RPC ", {{"kind": "evaluate", "id": "0"}})
        # Shorter than the job's sleep: a job that survives the stop is still
        # alive when this child ends on its own.
        time.sleep(5)
        """,
    )
    monkeypatch.setattr(shinka_evolve._Requests, "_request", _stopping_request(LoopStoppedError("lease lost")))
    pid = 0
    try:
        with pytest.raises(LoopStoppedError):
            ShinkaEvolveEngine(python).run(
                Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
            )
        pid = int(job_pid.read_text())
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail("The evaluation job outlived the stopped run.")
    finally:
        if pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def test_a_budget_stop_reports_the_best_version_the_child_reports_only_after_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read the child's progress after a budget stop, so a version it reports while it drains is the stop's result.

    The eval server scored the version before the stop: the engine takes a
    version's score only from the server's own records.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Stops the run at the child's first request.
    """
    python = _scripted_child(
        tmp_path,
        """
        emit("APP_NATIVE_RPC ", {"kind": "evaluate", "id": "0"})
        sys.stdin.read()
        emit("APP_NATIVE_PROGRESS ", {"event": "candidate", "candidate_id": 1, "candidate": "late", "score": 3.0})
        sys.exit(1)
        """,
    )
    monkeypatch.setattr(shinka_evolve._Requests, "_request", _stopping_request(BudgetReached()))
    server = EvalServer(lambda candidate, case: (3.0, {}), max_evals=5)
    server.evaluate("late", None)

    with pytest.raises(BudgetReached) as stopped:
        ShinkaEvolveEngine(python).run(Task("seed"), server, _context(tmp_path))

    assert stopped.value.result is not None
    assert (stopped.value.result.best_candidate, stopped.value.result.best_score) == ("late", 3.0)


def _wait_until_dead(pid: int) -> bool:
    """Wait up to ten seconds for a process to end.

    Args:
        pid: The process id.

    Returns:
        Whether the process ended in time.
    """
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def _idle_limits(monkeypatch: pytest.MonkeyPatch, start: float, after: list[float]) -> list[str]:
    """Set the idle limit of the child's start, and a new idle limit after each line the worker handles.

    The engine arms the limit from ``_IDLE_SECONDS`` at the start and again after
    each line. A loaded test host can slow the child's start past a short limit,
    so a test sets its short limit only after the line where it starts to count.

    Args:
        monkeypatch: Sets the limit and wraps ``_Requests.line``.
        start: The limit before the child's first line.
        after: The limit after the first, second and later lines; the last one repeats.

    Returns:
        The lines the worker handled, in order.
    """
    monkeypatch.setattr(shinka_evolve, "_IDLE_SECONDS", start)
    handled: list[str] = []
    line = shinka_evolve._Requests.line

    def counted(self: shinka_evolve._Requests, text: str, replies: io.StringIO | None) -> bool:
        """Handle the line, then set the limit the engine arms next.

        Args:
            self: The request handler.
            text: The line.
            replies: The child's stdin, or None in the drain.

        Returns:
            Whether a reply went to the child.
        """
        try:
            return line(self, text, replies)
        finally:
            handled.append(text)
            monkeypatch.setattr(shinka_evolve, "_IDLE_SECONDS", after[min(len(handled), len(after)) - 1])

    monkeypatch.setattr(shinka_evolve._Requests, "line", counted)
    return handled


def _record_timers(monkeypatch: pytest.MonkeyPatch, started: Path | None = None) -> list[threading.Timer]:
    """Record the timers the engine starts, and let each one count only once the child runs.

    A loaded host can start the child slowly. A limit that counts from the
    child's own first step can be short and still never end before that step.

    Args:
        monkeypatch: Replaces ``threading.Timer``.
        started: The file the child writes first, or None to count at once.

    Returns:
        The timers, in order; the list grows as the engine arms them.
    """
    timers: list[threading.Timer] = []

    class RecordedTimer(threading.Timer):
        """Run as the real timer does, after the child's first step."""

        def start(self) -> None:
            """Record the timer in the engine's own thread, then start it."""
            timers.append(self)
            super().start()

        def run(self) -> None:
            """Wait for the child's file, at most ten seconds, then count the real interval."""
            deadline = time.monotonic() + 10
            while started is not None and time.monotonic() < deadline:
                if (started.exists() and started.read_text()) or self.finished.wait(0.02):
                    break
            super().run()

    monkeypatch.setattr(threading, "Timer", RecordedTimer)
    return timers


def test_the_child_gets_the_memory_and_cpu_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set the address-space and CPU limits, since the child parses untrusted model replies.

    Args:
        monkeypatch: Turns the memory limit on.
    """
    monkeypatch.setattr(shinka_evolve, "_MEMORY_LIMITED", True)

    assert shinka_evolve._child_limits() == {
        "RLIMIT_AS": shinka_evolve._CHILD_MEMORY_BYTES,
        "RLIMIT_CPU": shinka_evolve._CHILD_CPU_SECONDS,
        "RLIMIT_FSIZE": shinka_evolve._CHILD_FILE_BYTES,
    }


def test_the_child_starts_with_no_preexec_fn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start the child with no ``preexec_fn``, which is not safe in the threaded worker.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces the child process.
    """
    _, children = _fake_popen(monkeypatch, "")

    ShinkaEvolveEngine("python")._drive(_requests(tmp_path, lambda candidate, case: (1.0, {})), tmp_path)

    assert children[0].popen.get("preexec_fn") is None


def test_the_real_child_runs_under_the_memory_and_cpu_limits(tmp_path: Path) -> None:
    """Read the limits inside the real child, so the limits reach the process that parses model replies.

    Only Linux lowers the address-space limit; elsewhere the child keeps the worker's.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    limits = tmp_path / "limits.json"
    python = _scripted_child(
        tmp_path,
        f"""
        import resource

        open({str(limits)!r}, "w").write(
            json.dumps(
                [
                    resource.getrlimit(resource.RLIMIT_AS),
                    resource.getrlimit(resource.RLIMIT_CPU),
                    resource.getrlimit(resource.RLIMIT_FSIZE),
                ]
            )
        )
        """,
    )

    with pytest.raises(ServiceError, match="ShinkaEvolve failed"):
        ShinkaEvolveEngine(python).run(
            Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
        )

    memory, cpu, size = (
        shinka_evolve._CHILD_MEMORY_BYTES,
        shinka_evolve._CHILD_CPU_SECONDS,
        shinka_evolve._CHILD_FILE_BYTES,
    )
    address_space = [memory, memory] if shinka_evolve._MEMORY_LIMITED else list(resource.getrlimit(resource.RLIMIT_AS))
    assert json.loads(limits.read_text()) == [address_space, [cpu, cpu], [size, size]]


def test_a_child_past_its_cpu_limit_is_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill a child that spins past its CPU limit, so a reply that makes a parser loop cannot hold the host.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Sets a one-second CPU limit.
    """
    python = _scripted_child(
        tmp_path,
        """
        end = time.monotonic() + 60
        while time.monotonic() < end:
            pass
        """,
    )
    monkeypatch.setattr(shinka_evolve, "_CHILD_CPU_SECONDS", 1)
    started = time.monotonic()

    with pytest.raises(ServiceError, match="ShinkaEvolve failed"):
        ShinkaEvolveEngine(python).run(
            Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
        )

    assert time.monotonic() - started < 30


@pytest.mark.parametrize(
    ("before", "start", "after"),
    [
        ("", 0.5, []),
        (
            """
        emit("APP_NATIVE_RPC ", {"kind": "evaluate", "id": "0", "candidate": "x"})
        sys.stdin.readline()
        """,
            30.0,
            [0.5],
        ),
        (
            """
        emit("APP_NATIVE_RPC ", {"kind": "evaluate", "id": "0", "candidate": "x"})
        sys.stdin.readline()
        emit("APP_NATIVE_PROGRESS ", {"event": "case_scored", "candidate_id": 0, "score": 1.0, "total": 1})
        emit("APP_NATIVE_LOG ", {"message": "scored"})
        """,
            30.0,
            [30.0, 30.0, 0.5],
        ),
    ],
    ids=["before-its-first-line", "after-a-reply", "after-a-progress-line"],
)
def test_a_child_that_goes_quiet_is_killed(
    before: str, start: float, after: list[float], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill the child's group and fail the run when the child writes nothing for the idle limit.

    The short limit starts only after the child's last line, so the kill comes after that line.

    Args:
        before: What the child does before it goes quiet.
        start: The idle limit before the child's first line, counted from the child's own start.
        after: The idle limit after each line.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Sets the idle limits and the timer.
    """
    child_pid = tmp_path / "child.pid"
    python = _scripted_child(
        tmp_path,
        f"""
        import os

        open({str(child_pid)!r}, "w").write(str(os.getpid()))
        """
        + before
        + """
        # Longer than the time limit below, so a missed kill fails the test, not hangs it.
        time.sleep(30)
        """,
    )
    _record_timers(monkeypatch, started=child_pid)
    handled = _idle_limits(monkeypatch, start, after)
    started = time.monotonic()

    with pytest.raises(ServiceError, match="wrote nothing"):
        ShinkaEvolveEngine(python).run(
            Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
        )

    assert time.monotonic() - started < 15
    assert len(handled) == before.count("emit(")
    assert _wait_until_dead(int(child_pid.read_text()))


def test_the_idle_limit_does_not_run_while_the_worker_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start the idle limit only once the reply is sent, so a slow scorer or model never kills the child.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Sets the idle limits.
    """
    python = _scripted_child(
        tmp_path,
        """
        # One write, so the request is already in the pipe when the short limit starts.
        log = json.dumps({"message": "ready"})
        rpc = json.dumps({"kind": "evaluate", "id": "0", "candidate": "x"})
        print(f"APP_NATIVE_LOG {nonce} {log}\\nAPP_NATIVE_RPC {nonce} {rpc}", flush=True)
        sys.stdin.readline()
        emit("APP_NATIVE_PROGRESS ", {"event": "candidate", "candidate_id": 0, "candidate": "x", "score": 1.0})
        """,
    )
    # The short limit runs from the ready line to the request: it is the limit
    # that a timer left running while the worker answers would hit.
    handled = _idle_limits(monkeypatch, 30.0, [1.5, 30.0])
    timers = _record_timers(monkeypatch)

    def slow(candidate: object, case: object) -> tuple[float, dict[str, object]]:
        """Score once no idle limit runs; one left running ends here, and it kills the child.

        Args:
            candidate: The version, ignored.
            case: The case, ignored.

        Returns:
            A score of one and no side information.
        """
        # The start and the ready line each armed a limit.
        assert len(timers) == 2
        for timer in timers:
            timer.join(20.0)
            assert not timer.is_alive()
        return 1.0, {}

    result = ShinkaEvolveEngine(python).run(Task("seed"), EvalServer(slow, max_evals=5), _context(tmp_path))

    assert (result.best_candidate, result.best_score) == ("x", 1.0)
    assert len(handled) == 3


def test_a_stopped_child_whose_group_holds_the_pipe_is_killed_after_the_drain_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill the group when a member keeps the output open past the drain limit after a budget stop.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Stops the run at the child's first request and sets a short drain limit.
    """
    holder_pid = tmp_path / "holder.pid"
    python = _scripted_child(
        tmp_path,
        f"""
        # It keeps the child's output open and ignores the closed reply stream.
        # Longer than the time limit below, so a missed drain limit fails the test, not hangs it.
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], stdin=subprocess.DEVNULL)
        open({str(holder_pid)!r}, "w").write(str(holder.pid))
        emit("APP_NATIVE_RPC ", {{"kind": "evaluate", "id": "0"}})
        sys.stdin.read()
        sys.exit(1)
        """,
    )
    monkeypatch.setattr(shinka_evolve._Requests, "_request", _stopping_request(BudgetReached()))
    monkeypatch.setattr(shinka_evolve, "_DRAIN_SECONDS", 0.5)
    started = time.monotonic()
    pid = 0
    try:
        with pytest.raises(BudgetReached):
            ShinkaEvolveEngine(python).run(
                Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
            )
        pid = int(holder_pid.read_text())
        assert time.monotonic() - started < 10
        assert _wait_until_dead(pid)
    finally:
        if pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


class _FakeChild:
    """Stand in for the child process and record the calls that end it."""

    def __init__(self, calls: list[str], output: str, **popen: object) -> None:
        """Keep the call record and the output the child writes.

        Args:
            calls: The shared record of ``wait`` and ``killpg`` calls.
            output: The child's whole output.
            **popen: ``Popen``'s keyword arguments.
        """
        self.calls = calls
        self.popen = popen
        self.pid = 4242
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(output)

    def wait(self) -> int:
        """Reap the child.

        Returns:
            Exit code zero.
        """
        self.calls.append("wait")
        return 0


def _fake_popen(monkeypatch: pytest.MonkeyPatch, output: str) -> tuple[list[str], list[_FakeChild]]:
    """Replace the child process and the group kill with recorders.

    Args:
        monkeypatch: Replaces ``subprocess.Popen`` and ``os.killpg``.
        output: The child's whole output.

    Returns:
        The record of ``wait`` and ``killpg`` calls, and the children started.
    """
    calls: list[str] = []
    children: list[_FakeChild] = []

    def popen(command: list[str], **kwargs: object) -> _FakeChild:
        """Start a fake child.

        Args:
            command: The child's command, ignored.
            **kwargs: ``Popen``'s keyword arguments.

        Returns:
            The fake child.
        """
        children.append(_FakeChild(calls, output, **kwargs))
        return children[-1]

    monkeypatch.setattr(shinka_evolve.subprocess, "Popen", popen)
    monkeypatch.setattr(shinka_evolve.os, "killpg", lambda pid, sig: calls.append("killpg"))
    return calls, children


@pytest.mark.parametrize("stopped", [False, True], ids=["finished", "budget-stop"])
def test_the_group_is_killed_before_the_leader_is_reaped(
    stopped: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill the group while the leader is unreaped, so its id cannot belong to an unrelated process.

    Args:
        stopped: Whether a budget stop ends the run, so the child drains first.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces the child process and stops the run at its first request.
    """
    calls, _ = _fake_popen(monkeypatch, 'APP_NATIVE_RPC n {"kind": "evaluate", "id": "0"}\n' if stopped else "")
    monkeypatch.setattr(shinka_evolve._Requests, "_request", _stopping_request(BudgetReached()))
    requests = _requests(tmp_path, lambda candidate, case: (1.0, {}))

    with pytest.raises(BudgetReached) if stopped else contextlib.nullcontext():
        ShinkaEvolveEngine("python")._drive(requests, tmp_path)

    assert calls == ["killpg", "wait"]


def test_the_child_hashes_strings_with_a_fixed_seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix the child's string hashing, so set order, and the run's steps, repeat on a resume.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces the child process.
    """
    _, children = _fake_popen(monkeypatch, "")

    ShinkaEvolveEngine("python")._drive(_requests(tmp_path, lambda candidate, case: (1.0, {})), tmp_path)

    env = children[0].popen["env"]
    assert isinstance(env, dict)
    assert env["PYTHONHASHSEED"] == "0"


def test_the_child_runs_one_math_thread_and_few_malloc_arenas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep thread buffers and malloc arenas from filling the child's address-space limit.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces the child process.
    """
    _, children = _fake_popen(monkeypatch, "")

    ShinkaEvolveEngine("python")._drive(_requests(tmp_path, lambda candidate, case: (1.0, {})), tmp_path)

    env = children[0].popen["env"]
    assert isinstance(env, dict)
    assert (env["OPENBLAS_NUM_THREADS"], env["OMP_NUM_THREADS"], env["MALLOC_ARENA_MAX"]) == ("1", "1", "2")


@pytest.mark.parametrize(
    "fields",
    [
        {"per_example": "ab"},
        {"per_example": [["0", "bad"]]},
        {"per_example": [["0"]]},
        {"per_example": [["0", float("nan")]]},
        {"total_evals": "many"},
        {"total_evals": True},
        {"candidate": ["good"]},
        {"candidate": {"part": "good"}},
        {"score": float("nan")},
        {"score": "2"},
    ],
    ids=[
        "per-example-text",
        "per-example-text-score",
        "per-example-no-pair",
        "per-example-nan",
        "total-evals-text",
        "total-evals-bool",
        "candidate-list",
        "candidate-wrong-shape",
        "score-nan",
        "score-text",
    ],
)
def test_a_malformed_scored_version_is_ignored(
    fields: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ignore a progress line with a malformed field, so child output can neither fail the run nor be its result.

    Args:
        fields: The malformed fields of the progress line.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Records the shown versions.
    """
    shown: list[object] = []
    monkeypatch.setattr(shinka_evolve, "emit_candidate", lambda callback, **kwargs: shown.append(kwargs))
    requests = _scored_requests(tmp_path)
    event = {"event": "candidate", "candidate_id": 1, "candidate": "good", "score": 2.0, "total_evals": 1, **fields}

    requests.line("APP_NATIVE_PROGRESS n " + json.dumps(event), io.StringIO())

    assert shown == []
    assert requests.best is None


def test_a_scored_case_with_a_score_that_is_not_finite_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ignore a case score that is not a finite number.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Records the shown case scores.
    """
    shown: list[object] = []
    monkeypatch.setattr(shinka_evolve, "emit_case_scored", lambda callback, **kwargs: shown.append(kwargs))
    requests = _scored_requests(tmp_path)
    event = {"event": "case_scored", "candidate_id": 1, "example_id": "0", "score": float("inf"), "total": 1}

    requests.line("APP_NATIVE_PROGRESS n " + json.dumps(event), io.StringIO())

    assert shown == []


def test_the_best_version_takes_its_score_from_the_eval_server(tmp_path: Path) -> None:
    """Keep the server's score of a version, and never a version the server did not score.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    requests = _scored_requests(tmp_path)

    _report(requests, "never-scored", 9.0, 1)
    assert requests.best is None
    _report(requests, "good", 9.0, 2)

    assert requests.best == {"candidate": "good", "score": 2.0}


@pytest.mark.parametrize(
    "document",
    [
        {"error": "upstream broke", "interrupted_incumbent": {"best_candidate": ["good"], "best_score": 3.0}},
        {"error": "upstream broke", "interrupted_incumbent": {"best_candidate": "never-scored", "best_score": 3.0}},
        {"error": "upstream broke", "interrupted_incumbent": "good", "metadata": ["x"]},
        {"best_candidate": ["good"], "best_score": 2.0},
        {"best_candidate": "never-scored", "best_score": 2.0},
        ["good"],
    ],
    ids=[
        "incumbent-list",
        "incumbent-never-scored",
        "incumbent-not-a-mapping",
        "result-list",
        "result-never-scored",
        "document-list",
    ],
)
def test_a_result_with_no_version_the_server_scored_fails_the_run(document: object, tmp_path: Path) -> None:
    """Fail the run, with no crash, when the child's result names no version the eval server scored.

    Args:
        document: The child's result document.
        tmp_path: Pytest's temporary folder.
    """
    workdir = tmp_path / "child"
    workdir.mkdir()
    (workdir / "stderr.log").write_text("")
    (workdir / "native_result.json").write_text(json.dumps(document))

    with pytest.raises(ServiceError, match="ShinkaEvolve failed"):
        ShinkaEvolveEngine._result(workdir, 0, _scored_requests(tmp_path))


def test_a_result_takes_its_score_and_evaluations_from_the_worker(tmp_path: Path) -> None:
    """Report the eval server's score and the worker's evaluation count, not the child's claims.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    workdir = tmp_path / "child"
    _write_result(workdir, {"best_candidate": "good", "best_score": 9.0, "total_evals": "many", "metadata": {"k": 1}})
    requests = _scored_requests(tmp_path)
    requests.evals = 2

    result = ShinkaEvolveEngine._result(workdir, 0, requests)

    assert (result.best_candidate, result.best_score, result.total_evals) == ("good", 2.0, 2)
    assert result.metadata["k"] == 1


@pytest.mark.parametrize(
    "seed_answer",
    [(None, {}), (None, {"status": "run_failed", "feedback": "Run failed: boom"})],
    ids=["metric-error", "run-failed"],
)
def test_a_run_where_every_version_fails_finishes_on_the_seed_with_no_score(
    seed_answer: tuple[None, dict[str, str]], tmp_path: Path
) -> None:
    """Keep the seed with no score when the child ends cleanly on it after every version failed (SKY-751).

    Args:
        seed_answer: The scorer's answer for the seed.
        tmp_path: Pytest's temporary folder.
    """
    requests = _requests(tmp_path, lambda candidate, case: seed_answer)
    requests._evaluate({"candidate": "seed", "example": {"id": 0}})
    workdir = tmp_path / "child"
    _write_result(workdir, {"best_candidate": "seed", "best_score": None, "metadata": {"k": 1}})

    result = ShinkaEvolveEngine._result(workdir, 0, requests)

    assert (result.best_candidate, result.best_score, result.total_evals) == ("seed", None, 1)
    assert result.metadata["k"] == 1


@pytest.mark.parametrize(
    ("seed", "returncode", "document"),
    [
        ("seed", 0, {"best_candidate": "bad", "best_score": None}),
        ("seed", 1, {"best_candidate": "seed", "best_score": None}),
        ("seed", 0, {"best_candidate": "seed", "best_score": None, "error": "upstream broke"}),
        ("seed", 0, {"best_candidate": "seed", "best_score": 0.5}),
        (None, 0, {"best_score": None}),
    ],
    ids=["not-the-seed", "child-failed", "child-reported-an-error", "child-claims-a-score", "task-with-no-seed"],
)
def test_a_result_with_no_score_fails_the_run_unless_it_is_a_clean_end_on_the_seed(
    seed: str | None, returncode: int, document: dict[str, object], tmp_path: Path
) -> None:
    """Fail the run on a version with no score that is not the seed, or on a child that failed.

    A claimed score for a seed the eval server holds no score for is also a
    failure, and so is a result that names no version in a task with no seed.

    Args:
        seed: The task's seed.
        returncode: The child's exit code.
        document: The child's result document.
        tmp_path: Pytest's temporary folder.
    """
    requests = _requests(tmp_path, lambda candidate, case: (None, {}))
    requests.task = replace(requests.task, seed_candidate=seed)
    for candidate in ("seed", "bad"):
        requests._evaluate({"candidate": candidate, "example": {"id": 0}})
    workdir = tmp_path / "child"
    _write_result(workdir, document)

    with pytest.raises(ServiceError, match="ShinkaEvolve failed"):
        ShinkaEvolveEngine._result(workdir, returncode, requests)


@pytest.mark.parametrize("score", [float("nan"), float("inf")], ids=["nan", "inf"])
def test_a_version_with_a_score_that_is_not_finite_is_never_the_best_or_the_result(
    score: float, tmp_path: Path
) -> None:
    """Keep no best version and fail the run when the scorer gives a score that is not finite.

    Args:
        score: The scorer's score for every case.
        tmp_path: Pytest's temporary folder.
    """
    requests = _requests(tmp_path, lambda candidate, case: (score, {}))
    requests._evaluate({"candidate": "good", "example": {"id": 0}})
    _report(requests, "good", 1.0, 1)
    workdir = tmp_path / "child"
    _write_result(workdir, {"best_candidate": "good", "best_score": 1.0})

    assert requests.best is None
    with pytest.raises(ServiceError, match="ShinkaEvolve failed"):
        ShinkaEvolveEngine._result(workdir, 0, requests)


def test_a_partial_result_document_keeps_the_best_reported_version(tmp_path: Path) -> None:
    """Treat a result document cut off in its write as no document.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    workdir = tmp_path / "child"
    _write_result(workdir, None)
    (workdir / "native_result.json").write_text('{"best_candidate": "go')
    requests = _scored_requests(tmp_path)
    _report(requests, "good", 2.0, 1)

    result = ShinkaEvolveEngine._result(workdir, -9, requests)

    assert (result.best_candidate, result.best_score) == ("good", 2.0)


def test_a_failure_message_holds_only_the_end_of_the_stderr_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read only the end of the stderr log, which the child can make large.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Sets a short tail.
    """
    workdir = tmp_path / "child"
    _write_result(workdir, None)
    (workdir / "stderr.log").write_text("HEAD" + "x" * 20 + "the-real-error")
    monkeypatch.setattr(shinka_evolve, "_STDERR_TAIL_BYTES", 20)

    with pytest.raises(ServiceError) as failed:
        ShinkaEvolveEngine._result(workdir, 1, _scored_requests(tmp_path))

    assert str(failed.value) == "ShinkaEvolve failed: " + "x" * 6 + "the-real-error"


def test_a_malformed_progress_line_in_the_drain_keeps_the_budget_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raise the budget stop, not a parse error, when the child reports a malformed version while it drains.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Stops the run at the child's first request.
    """
    python = _scripted_child(
        tmp_path,
        """
        emit("APP_NATIVE_RPC ", {"kind": "evaluate", "id": "0"})
        sys.stdin.read()
        emit("APP_NATIVE_PROGRESS ", {"event": "candidate", "candidate_id": 1, "candidate": ["x"], "score": 3.0})
        emit("APP_NATIVE_PROGRESS ", {"event": "candidate", "candidate_id": 2, "candidate": "y", "score": 3.0,
                                      "per_example": "ab", "total_evals": "many"})
        sys.exit(1)
        """,
    )
    monkeypatch.setattr(shinka_evolve._Requests, "_request", _stopping_request(BudgetReached()))

    with pytest.raises(BudgetReached) as stopped:
        ShinkaEvolveEngine(python).run(
            Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
        )

    assert stopped.value.result is None


# Indented as the scripted bodies around it, which are dedented as one block.
_SCORE_ONE_VERSION = """
        emit("APP_NATIVE_RPC ", {"kind": "evaluate", "id": "0", "candidate": "x"})
        sys.stdin.readline()
        emit("APP_NATIVE_PROGRESS ", {"event": "candidate", "candidate_id": 0, "candidate": "x", "score": 1.0})
"""


def test_a_child_that_goes_quiet_after_a_scored_version_returns_that_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the best scored version when the worker stops a child that went quiet.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Sets the idle limits.
    """
    child_pid = tmp_path / "child.pid"
    python = _scripted_child(
        tmp_path,
        f"""
        import os

        open({str(child_pid)!r}, "w").write(str(os.getpid()))
        """
        + _SCORE_ONE_VERSION
        + """
        # Longer than the time limit below, so a missed kill fails the test, not hangs it.
        time.sleep(30)
        """,
    )
    # The short limit starts at the scored version, so the kill comes after it.
    handled = _idle_limits(monkeypatch, 30.0, [30.0, 1.0])
    started = time.monotonic()

    result = ShinkaEvolveEngine(python).run(
        Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
    )

    assert (result.best_candidate, result.best_score) == ("x", 1.0)
    assert len(handled) == 2
    assert time.monotonic() - started < 15
    assert _wait_until_dead(int(child_pid.read_text()))


@pytest.mark.parametrize("scored", [False, True], ids=["before-a-scored-version", "after-a-scored-version"])
def test_a_child_that_writes_an_overlong_line_is_stopped(
    scored: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop reading at the line limit, kill the child, and keep the best scored version if there is one.

    Args:
        scored: Whether the child reports a scored version before the long line.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Sets a short line limit.
    """
    child_pid = tmp_path / "child.pid"
    python = _scripted_child(
        tmp_path,
        f"""
        import os

        open({str(child_pid)!r}, "w").write(str(os.getpid()))
        """
        + (_SCORE_ONE_VERSION if scored else "")
        + """
        print("y" * 1000, flush=True)
        # Longer than the time limit below, so a missed kill fails the test, not hangs it.
        time.sleep(20)
        """,
    )
    monkeypatch.setattr(shinka_evolve, "_LINE_CHARS", 300)
    server = EvalServer(lambda candidate, case: (1.0, {}), max_evals=5)
    started = time.monotonic()

    if scored:
        result = ShinkaEvolveEngine(python).run(Task("seed"), server, _context(tmp_path))
        assert (result.best_candidate, result.best_score) == ("x", 1.0)
    else:
        with pytest.raises(ServiceError, match="longer than 300 characters"):
            ShinkaEvolveEngine(python).run(Task("seed"), server, _context(tmp_path))

    assert time.monotonic() - started < 10
    assert _wait_until_dead(int(child_pid.read_text()))


def test_a_line_at_the_limit_with_its_newline_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read a line whose newline falls within the limit, and refuse one character more.

    Args:
        monkeypatch: Sets a short line limit.
    """
    monkeypatch.setattr(shinka_evolve, "_LINE_CHARS", 4)

    assert shinka_evolve._read_line(io.StringIO("abc\nabc")) == "abc"
    assert shinka_evolve._read_line(io.StringIO("abc")) == "abc"
    assert shinka_evolve._read_line(io.StringIO("")) is None
    with pytest.raises(shinka_evolve._OverlongLineError):
        shinka_evolve._read_line(io.StringIO("abcd\n"))


def test_an_overlong_line_in_the_drain_keeps_the_budget_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End the drain at an overlong line, and raise the budget stop with the version reported before it.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Stops the run at the child's first request and sets a short line limit.
    """
    python = _scripted_child(
        tmp_path,
        """
        emit("APP_NATIVE_RPC ", {"kind": "evaluate", "id": "0"})
        sys.stdin.read()
        emit("APP_NATIVE_PROGRESS ", {"event": "candidate", "candidate_id": 1, "candidate": "late", "score": 3.0})
        print("y" * 1000, flush=True)
        sys.exit(1)
        """,
    )
    monkeypatch.setattr(shinka_evolve._Requests, "_request", _stopping_request(BudgetReached()))
    monkeypatch.setattr(shinka_evolve, "_LINE_CHARS", 300)
    server = EvalServer(lambda candidate, case: (3.0, {}), max_evals=5)
    server.evaluate("late", None)

    with pytest.raises(BudgetReached) as stopped:
        ShinkaEvolveEngine(python).run(Task("seed"), server, _context(tmp_path))

    assert stopped.value.result is not None
    assert (stopped.value.result.best_candidate, stopped.value.result.best_score) == ("late", 3.0)


# Deep enough that ``json.loads`` raises ``RecursionError``, not ``ValueError``.
_DEEP = "[" * 100_000


@pytest.mark.parametrize("prefix", ["APP_NATIVE_LOG ", "APP_NATIVE_PROGRESS "], ids=["log", "progress"])
def test_a_deeply_nested_log_or_progress_line_does_not_stop_the_run(
    prefix: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep a deeply nested log or progress line as plain output, and go on to the child's next lines.

    Args:
        prefix: The frame of the nested line.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Records the plain output lines.
    """
    plain: list[str] = []
    monkeypatch.setattr(sandbox_log, "stream_line", lambda line, **kwargs: plain.append(line))
    python = _scripted_child(
        tmp_path,
        f"""
        print(f"{prefix}{{nonce}} {_DEEP}", flush=True)
        """
        + _SCORE_ONE_VERSION,
    )

    result = ShinkaEvolveEngine(python).run(
        Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
    )

    assert (result.best_candidate, result.best_score) == ("x", 1.0)
    assert plain == [_DEEP]


def test_a_deeply_nested_request_is_a_malformed_request(tmp_path: Path) -> None:
    """Refuse a deeply nested request as malformed, not with the parser's ``RecursionError``.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    requests = _requests(tmp_path, lambda candidate, case: (1.0, {}))

    with pytest.raises(ServiceError, match="malformed request"):
        requests.line(f"APP_NATIVE_RPC n {_DEEP}", io.StringIO())


def _fail_to_show(callback: object, **fields: object) -> None:
    """Fail as a broken progress callback does.

    Args:
        callback: The run's progress callback, ignored.
        **fields: The version's fields, ignored.

    Raises:
        RuntimeError: Always.
    """
    raise RuntimeError("the progress callback broke")


@pytest.mark.parametrize("broken", ["deep-line", "progress-error"])
def test_a_line_the_drain_cannot_read_keeps_the_budget_stop(
    broken: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raise the budget stop with its best version when a line in the drain fails to parse or to show.

    Args:
        broken: A deeply nested progress line, or a progress callback that fails.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Stops the run at the child's first request, and breaks the progress callback.
    """
    deep = f'print(f"APP_NATIVE_PROGRESS {{nonce}} {_DEEP}", flush=True)' if broken == "deep-line" else ""
    python = _scripted_child(
        tmp_path,
        f"""
        emit("APP_NATIVE_RPC ", {{"kind": "evaluate", "id": "0"}})
        sys.stdin.read()
        {deep}
        emit("APP_NATIVE_PROGRESS ", {{"event": "candidate", "candidate_id": 1, "candidate": "late", "score": 3.0}})
        sys.exit(1)
        """,
    )
    monkeypatch.setattr(shinka_evolve._Requests, "_request", _stopping_request(BudgetReached()))
    if broken == "progress-error":
        monkeypatch.setattr(shinka_evolve, "emit_candidate", _fail_to_show)
    server = EvalServer(lambda candidate, case: (3.0, {}), max_evals=5)
    server.evaluate("late", None)

    with pytest.raises(BudgetReached) as stopped:
        ShinkaEvolveEngine(python).run(Task("seed"), server, _context(tmp_path))

    assert stopped.value.result is not None
    assert (stopped.value.result.best_candidate, stopped.value.result.best_score) == ("late", 3.0)


# Raw bytes that are not UTF-8, as upstream writes when it prints a model text with a lone surrogate.
_INVALID_UTF8_LINE = """
        sys.stdout.flush()
        sys.stdout.buffer.write(b"\\xff\\n")
        sys.stdout.buffer.flush()
"""


def test_a_line_that_is_not_utf8_does_not_stop_the_run(tmp_path: Path) -> None:
    """Read past a line with an invalid byte, and go on to the child's next lines.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _scripted_child(tmp_path, _INVALID_UTF8_LINE + _SCORE_ONE_VERSION)

    result = ShinkaEvolveEngine(python).run(
        Task("seed"), EvalServer(lambda candidate, case: (1.0, {}), max_evals=5), _context(tmp_path)
    )

    assert (result.best_candidate, result.best_score) == ("x", 1.0)


def test_a_line_that_is_not_utf8_in_the_drain_keeps_the_budget_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raise the budget stop with its best version when the child writes an invalid byte while it drains.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Stops the run at the child's first request.
    """
    python = _scripted_child(
        tmp_path,
        """
        emit("APP_NATIVE_RPC ", {"kind": "evaluate", "id": "0"})
        sys.stdin.read()
        """
        + _INVALID_UTF8_LINE
        + """
        emit("APP_NATIVE_PROGRESS ", {"event": "candidate", "candidate_id": 1, "candidate": "late", "score": 3.0})
        sys.exit(1)
        """,
    )
    monkeypatch.setattr(shinka_evolve._Requests, "_request", _stopping_request(BudgetReached()))
    server = EvalServer(lambda candidate, case: (3.0, {}), max_evals=5)
    server.evaluate("late", None)

    with pytest.raises(BudgetReached) as stopped:
        ShinkaEvolveEngine(python).run(Task("seed"), server, _context(tmp_path))

    assert stopped.value.result is not None
    assert (stopped.value.result.best_candidate, stopped.value.result.best_score) == ("late", 3.0)


def _two_case_requests(tmp_path: Path, scores: dict[str, float]) -> shinka_evolve._Requests:
    """Build a request handler for a task with two cases.

    Args:
        tmp_path: Pytest's temporary folder.
        scores: Each version's score on every case.

    Returns:
        A handler for the nonce ``n``.
    """
    task = Task("seed", cases=[{"input": "a"}, {"input": "b"}])
    ctx = EngineContext(reflection_lm=lambda prompt: "", run_dir=str(tmp_path), call_model=None)
    server = EvalServer(lambda candidate, case: (scores[candidate], {}), max_evals=10)
    return shinka_evolve._Requests(task, server, ctx, "n")


def _evaluate_line(candidate: str, example: dict[str, int] | None) -> str:
    """Frame one evaluation request line of the child, for the nonce ``n``.

    Args:
        candidate: The version.
        example: The case the child names, or None for no case.

    Returns:
        The framed line.
    """
    request = {"id": "0", "kind": "evaluate", "candidate": candidate, "example": example, "candidate_id": 1}
    return "APP_NATIVE_RPC n " + json.dumps(request)


def test_a_version_scored_on_only_some_cases_is_never_the_best(tmp_path: Path) -> None:
    """Keep a version scored on every case over a higher version scored on only some, whose mean is partial.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    requests = _two_case_requests(tmp_path, {"x": 1.0, "y": 0.5})
    requests.line(_evaluate_line("x", {"id": 0}), io.StringIO())
    for index in (0, 1):
        requests.line(_evaluate_line("y", {"id": index}), io.StringIO())

    _report(requests, "x", 1.0, 1)
    _report(requests, "y", 0.5, 2)

    assert requests.best == {"candidate": "y", "score": 0.5}
    assert requests.recorded_score("x") is None


def test_of_two_versions_with_the_same_full_score_the_first_stays_the_best(tmp_path: Path) -> None:
    """Keep the first version scored on every case when a later one only ties its score.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    requests = _two_case_requests(tmp_path, {"x": 0.5, "y": 0.5})
    for candidate in ("x", "y"):
        for index in (0, 1):
            requests.line(_evaluate_line(candidate, {"id": index}), io.StringIO())

    _report(requests, "x", 0.5, 1)
    _report(requests, "y", 0.5, 2)

    assert requests.best == {"candidate": "x", "score": 0.5}


def test_an_evaluation_with_no_case_in_a_task_with_cases_is_refused_to_the_child(tmp_path: Path) -> None:
    """Answer an evaluation that names no case with an error that stops the child, and score nothing.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    requests = _two_case_requests(tmp_path, {"x": 1.0})
    replies = io.StringIO()

    assert requests.line(_evaluate_line("x", None), replies) is True

    assert json.loads(replies.getvalue()) == {"id": "0", "error": "The evaluation names no case."}
    assert (requests.server.used, requests.evals) == (0, 0)


def _propose(requests: shinka_evolve._Requests, request_id: str, files: dict[str, str], task: str) -> dict:
    """Send one ``propose`` request as the child does, and read the reply.

    Args:
        requests: The engine's request handler.
        request_id: The request id.
        files: The parent's files.
        task: The mutation task.

    Returns:
        The reply.
    """
    replies = io.StringIO()
    body = json.dumps({"id": request_id, "kind": "propose", "files": files, "task": task})
    assert requests.line(f"APP_NATIVE_RPC n {body}", replies) is True
    return json.loads(replies.getvalue())


def _propose_context(tmp_path: Path, step: Callable[..., str], **fields: object) -> EngineContext:
    """Build a context with fake trees, whose ``ctx.propose`` runs ``step``.

    Args:
        tmp_path: Pytest's temporary folder.
        step: The fake harness step.
        **fields: Context fields that replace the fakes.

    Returns:
        The context; ``put_files`` always gives the tree ``parent``.
    """
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        call_model=lambda messages, tools: None,  # type: ignore[arg-type,return-value]
        put_files=lambda *args: "parent",  # type: ignore[arg-type,return-value]
        read_file=lambda *args: None,
        file_ids=lambda *args: {},
        repo_seed=RepoSeed("seed"),
        proposer=cast(Any, step),
    )
    return replace(ctx, **fields)  # type: ignore[arg-type]


def _requests_for(ctx: EngineContext) -> shinka_evolve._Requests:
    """Build the request handler of a run with one case.

    Args:
        ctx: The run context.

    Returns:
        The handler.
    """
    return shinka_evolve._Requests(Task("seed"), EvalServer(lambda c, e: (1.0, {}), max_evals=5), ctx, "n")


def test_each_proposal_is_one_harness_step_on_the_parents_tree_and_files_the_tree_it_leaves(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Write the parent's files over the seed, run ``ctx.propose`` on that tree, and file the tree it leaves (SKY-1095).

    The version holds the text files that differ from the seed. A seed file the step leaves as it was stays out.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = loop_tests._store(trees, {"main.py": b"seed\n", "other.py": b"same\n"})
    calls: list[tuple[str, dict[str, bytes]]] = []

    def step(ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Record the task and the parent's files, then write a child version.

        Args:
            ctx: The engine's context.
            task_text: The task.
            tree: The parent's tree.
            session: The engine's label for the step; not used.

        Returns:
            The child's tree.
        """
        del session
        assert ctx.read_file is not None
        assert ctx.put_files is not None
        calls.append((task_text, {path: ctx.read_file(tree, path) or b"" for path in ("main.py", "other.py")}))
        return ctx.put_files({"main.py": b"child\n", "notes.md": b"why\n"}, tree)

    ctx = replace(loop.context(repo_seed=RepoSeed(seed)), proposer=step)

    reply = _propose(_requests_for(ctx), "1", {"main.py": "parent\n"}, "Improve this program:\nparent\n")

    assert reply == {"id": "1", "files": {"main.py": "child\n", "notes.md": "why\n"}}
    assert calls == [("Improve this program:\nparent\n", {"main.py": b"parent\n", "other.py": b"same\n"})]


def test_a_step_from_a_parent_rebuilt_over_the_seed_gets_the_proposer_setup_output(
    owner: tuple[User, int], engine: Engine, step_log: StepLogStore, trees: TreeStore, tmp_path: Path
) -> None:
    """Give the step the ``[proposer] setup`` output on a parent tree that no step returned (SKY-1095).

    ``put_files`` rebuilds a parent over the seed, so its tree id can differ from every version a step left. The
    entry fails without ``deps/lib.txt``, and the setup output is never part of the version.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
    """
    loop, _, _ = _loop(owner, engine, step_log, trees, tmp_path, generation=1)
    seed = loop_tests._store(trees, {"main.py": b"seed\n"})
    options = SimpleNamespace(
        model="m",
        max_token_cost=None,
        reasoning_effort=None,
        budget_route=None,
        gateway=SimpleNamespace(url=""),
        proposer=BlackboxProposer(
            harness=BLACKBOX_HARNESS_CUSTOM, run_command='[ "$(cat deps/lib.txt)" = lib ] && printf x >> main.py'
        ),
        repo={
            "file_proposer": True,
            "proposer_setup": ["sh", "-c", "mkdir deps && printf lib > deps/lib.txt"],
            "proposer_hosts": [],
        },
    )
    ctx = replace(loop.context(repo_seed=RepoSeed(seed), native_options=options), proposer=HarnessProposer())
    requests = _requests_for(ctx)

    first = _propose(requests, "1", {"main.py": "parent\n"}, "task")
    second = _propose(requests, "2", {"main.py": "other\n"}, "task")

    assert first == {"id": "1", "files": {"main.py": "parent\nx"}}
    assert second == {"id": "2", "files": {"main.py": "other\nx"}}


def test_a_harness_step_that_fails_or_changes_nothing_is_a_failed_mutation(tmp_path: Path) -> None:
    """Fail the mutation when ``ctx.propose`` gives back the parent's tree, as it does for a failed step (SKY-1095).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    ctx = _propose_context(tmp_path, lambda ctx, task_text, tree, **_: tree)

    reply = _propose(_requests_for(ctx), "1", {"main.py": "parent\n"}, "task")

    assert reply == {"id": "1", "error": "The harness step failed or changed no file."}


@pytest.mark.parametrize(
    ("error", "message"),
    [(ValueError("bad path"), "bad path"), (TreeRejectedError("s1", "bad path"), "Step s1: bad path")],
)
def test_a_tree_the_loop_refuses_is_a_failed_mutation(error: Exception, message: str, tmp_path: Path) -> None:
    """Fail only the mutation when the loop refuses the parent's or the step's tree (SKY-1095).

    Args:
        error: The loop's refusal.
        message: The refusal's text.
        tmp_path: Pytest's temporary folder.
    """

    def step(ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Refuse the step's tree.

        Args:
            ctx: The engine's context.
            task_text: The task.
            tree: The parent's tree.
            session: The engine's label for the step; not used.

        Raises:
            Exception: Always, the parametrized refusal.
        """
        raise error

    reply = _propose(_requests_for(_propose_context(tmp_path, step)), "1", {}, "task")

    assert reply == {"id": "1", "error": f"The harness step left no usable version: {message}"}


def test_a_proposal_on_a_context_with_no_trees_stops_the_run(tmp_path: Path) -> None:
    """Stop the run when the context cannot write or read trees, since every mutation would fail (SKY-1095).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    ctx = _propose_context(tmp_path, lambda ctx, task_text, tree, **_: "after", file_ids=None)

    with pytest.raises(ServiceError, match="engine loop's trees"):
        _propose(_requests_for(ctx), "1", {}, "task")


def test_a_malformed_proposal_stops_the_run(tmp_path: Path) -> None:
    """Stop the run when the child sends a proposal whose files are not text (SKY-1095).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    requests = _requests_for(_propose_context(tmp_path, lambda ctx, task_text, tree, **_: "after"))

    with pytest.raises(ServiceError, match="malformed proposal"):
        requests.line('APP_NATIVE_RPC n {"id": "2", "kind": "propose", "files": {"a": 1}, "task": "t"}', io.StringIO())


def test_the_version_leaves_out_each_git_part(tmp_path: Path) -> None:
    """Leave ``.git`` parts, in any letter case, out of the version (SKY-1095).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    ids = {
        "after": {"main.py": "a", "sub/.GIT/x": "b", ".git/config": "c"},
        "parent": {},
    }
    ctx = _propose_context(
        tmp_path,
        lambda ctx, task_text, tree, **_: "after",
        file_ids=lambda tree: ids.get(tree, {}),
        read_file=lambda tree, path: b"text\n",
    )

    assert _propose(_requests_for(ctx), "1", {}, "task") == {"id": "1", "files": {"main.py": "text\n"}}


def test_a_step_that_leaves_too_many_files_is_a_failed_mutation_with_no_read(tmp_path: Path) -> None:
    """Fail the mutation of a step that adds more files than a tree listing holds, before any read (SKY-1095).

    A step that runs ``npm install`` leaves thousands of ignored files; reading each would cost thousands of reads
    and a reply of many megabytes.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    count = shinka_bundle._MAX_TREE_ENTRIES + 1
    ids = {"after": {f"node_modules/m{index}.js": str(index) for index in range(count)}}
    reads: list[str] = []
    ctx = _propose_context(
        tmp_path,
        lambda ctx, task_text, tree, **_: "after",
        file_ids=lambda tree: ids.get(tree, {}),
        read_file=lambda tree, path: reads.append(path) or b"text\n",
    )

    reply = _propose(_requests_for(ctx), "1", {}, "task")

    assert reply == {
        "id": "1",
        "error": f"The harness step added or changed more than {shinka_bundle._MAX_TREE_ENTRIES} files."
        " Make it write its tools and caches outside the repository, or remove them before it exits.",
    }
    assert reads == []


def test_a_step_that_leaves_exactly_the_file_cap_is_read_in_full(tmp_path: Path) -> None:
    """Read every file of a step that changes exactly as many files as a tree listing holds (SKY-1095).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    paths = [f"gen/m{index}.js" for index in range(shinka_bundle._MAX_TREE_ENTRIES)]
    ids = {"after": {path: path for path in paths}}
    reads: list[str] = []
    ctx = _propose_context(
        tmp_path,
        lambda ctx, task_text, tree, **_: "after",
        file_ids=lambda tree: ids.get(tree, {}),
        read_file=lambda tree, path: reads.append(path) or b"text\n",
    )

    reply = _propose(_requests_for(ctx), "1", {}, "task")

    assert reply == {"id": "1", "files": dict.fromkeys(paths, "text\n")}
    assert sorted(reads) == sorted(paths)


def test_a_proposal_checks_the_budget_before_the_harness_step_runs(tmp_path: Path) -> None:
    """Stop at the budget check, before the harness step starts (SKY-1095).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    steps: list[str] = []

    def check_budget() -> None:
        """Refuse the run's next paid step.

        Raises:
            BudgetReached: Always.
        """
        raise BudgetReached()

    ctx = _propose_context(
        tmp_path, lambda ctx, task_text, tree, **_: steps.append(tree) or "after", check_budget=check_budget
    )

    with pytest.raises(BudgetReached):
        _propose(_requests_for(ctx), "1", {"main.py": "parent\n"}, "task")
    assert steps == []


def test_a_run_with_no_harness_proposer_stops_at_its_first_new_version(tmp_path: Path) -> None:
    """Stop the run when the context has no harness proposer, as a run outside a repository has none (SKY-1095).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    ctx = _propose_context(tmp_path, lambda ctx, task_text, tree, **_: "after", proposer=None)

    with pytest.raises(RuntimeError, match="no harness proposer"):
        _propose(_requests_for(ctx), "1", {}, "task")
