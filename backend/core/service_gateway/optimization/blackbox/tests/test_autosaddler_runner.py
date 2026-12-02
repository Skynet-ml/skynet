"""Tests for the AutoSaddler runner: its worker channel, its session transports (SKY-1096) and its native box mode.

The pinned upstream package needs Python 3.12 and is only in the worker
image, so most tests cover the parts that do not import it; the end-to-end
native tests skip without an interpreter that carries it. The engine tests in
``test_autosaddler.py`` drive the channel and the session transports through
a real engine loop.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import math
import os
import random
import shlex
import signal
import subprocess
import sys
import tarfile
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from core.exceptions import ServiceError

from .. import autosaddler, autosaddler_runner, harness_bridge, native_runtime, repo_tree

# The runner needs the pinned upstream package on Python 3.12, which the
# backend venv does not carry; point this at an interpreter that has it.
_PYTHON_ENV = "APP_AUTOSADDLER_PYTHON"
_LEGACY_PYTHON_ENV = "SKYNET_AUTOSADDLER_PYTHON"

_WRAPPER = '''
import importlib.util, json, sys, traceback
from pathlib import Path
from autosaddler.v2.core.domain import Cost, canonical_json
from autosaddler.v2.prompting.models import SessionResult, Usage

spec = importlib.util.spec_from_file_location("autosaddler_runner", sys.argv[2])
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class ScriptedProvider:
    """Answer every upstream session with a schema-valid, vowel-adding patch."""

    def __init__(self, model):
        self.model = model
        Path("sessions.log").touch()

    async def run(self, request):
        kind = request.spec.kind
        context = json.loads(request.spec.workspace_files[".autosaddler/session_context.json"])
        if kind == "diagnose_patch":
            assert ".autosaddler/training_evidence.json" in request.spec.workspace_files
            components = json.loads((request.workspace / "candidate.json").read_text())
            output = {
                "schema_version": "app-autosaddler-diagnosis/v1",
                "intent": "add vowels",
                "diagnosis": "too few vowels",
                "expected_effect": "higher density",
                "updates": {name: text + "aaa" for name, text in components.items()},
            }
        elif kind == "evolve":
            with Path("evolve.log").open("a") as log:
                log.write(json.dumps(context["candidate_ids"]) + "\\n")
            output = {
                "schema_version": "app-autosaddler-evolution/v1",
                "parent_ids": [context["candidate_ids"][-1]],
                "component_sources": {},
                "rationale": "continue from the newest accepted candidate",
            }
        else:
            output = {"schema_version": "app-autosaddler-reflection/v1", "lessons": []}
        with Path("sessions.log").open("a") as log:
            log.write(kind + "\\n")
        usage = Usage(input_tokens=5, output_tokens=3, model=self.model)
        return SessionResult(
            status="completed",
            structured_output=output,
            raw_response=canonical_json(output),
            tool_calls=(),
            usage=(usage,),
            cost=Cost(sessions=1, input_tokens=5, output_tokens=3),
        )


# The proposer harness is the only provider path; script it in place of a real harness.
runner.harness_provider = lambda proposer, model, on_refusal=None: ScriptedProvider(model)
original_execute = runner.execute


def execute(payload):
    """Keep the traceback of a failure visible to the test."""
    try:
        return original_execute(payload)
    except Exception:
        traceback.print_exc()
        raise


runner.execute = execute
sys.exit(runner.main())
'''


def _runner_files() -> dict[str, str]:
    """Collect the runner, the harness bridge and the pinned plugin that the child runs next to.

    Returns:
        Relative file paths mapped to their text.
    """
    runner = Path(autosaddler_runner.__file__)
    bridge = Path(harness_bridge.__file__)
    files = {
        runner.name: runner.read_text(encoding="utf-8"),
        bridge.name: bridge.read_text(encoding="utf-8"),
        "exec_shim.py": bridge.with_name("exec_shim.py").read_text(encoding="utf-8"),
        "repo_tree.py": Path(repo_tree.__file__).read_text(encoding="utf-8"),
    }
    plugin = runner.with_name("autosaddler_plugin")
    for asset in sorted([*plugin.rglob("*.md"), plugin / "LICENSE"]):
        files[f"autosaddler_plugin/{asset.relative_to(plugin).as_posix()}"] = asset.read_text(encoding="utf-8")
    return files


def _upstream_python() -> str | None:
    """Find an interpreter that can import the pinned upstream package.

    Returns:
        The interpreter path, or ``None`` when no candidate carries AutoSaddler on Python 3.12+.
    """
    for candidate in (os.environ.get(_PYTHON_ENV), os.environ.get(_LEGACY_PYTHON_ENV), sys.executable):
        if not candidate:
            continue
        probe = subprocess.run(
            [candidate, "-c", "import sys, autosaddler.v2.core.engine; assert sys.version_info >= (3, 12)"],
            capture_output=True,
            timeout=60,
            check=False,
        )
        if probe.returncode == 0:
            return candidate
    return None


def _vowel_fraction(text: str) -> float:
    """Score text by its vowel density.

    Args:
        text: Candidate text.

    Returns:
        Vowel fraction in ``[0, 1]``.
    """
    return sum(ch in "aeiou" for ch in text) / max(1, len(text))


class _ReplayHost:
    """A fake worker host: it answers every runner request from fixed rules, and records the requests.

    It keeps the trees that the runner writes. The fake harness step reads the session's output schema from
    its tree, edits the repository in a repository diagnosis, and writes a schema-valid session output. The
    fake model picks the last parent for the evolve call of a repository run, and answers the reflect call
    with no lessons.
    """

    def __init__(self, files: dict[str, bytes]) -> None:
        """Hold the seed tree's files.

        Args:
            files: The seed tree's file bytes by path.
        """
        self.files = files
        self.trees: dict[str, dict[str, bytes]] = {}
        self.requests: list[dict[str, Any]] = []
        self.patches = 0

    def answer(self, request: dict[str, Any]) -> dict[str, Any]:
        """Answer one request.

        Args:
            request: The runner's request.

        Returns:
            The reply.
        """
        op = request["op"]
        if op == "model":
            content = request["prompt"][-1]["content"]
            marker = "## .autosaddler/session_output_schema.json\n\n"
            if marker in content:
                schema, _ = json.JSONDecoder().raw_decode(content, content.index(marker) + len(marker))
                if "parent_ids" in schema["properties"]:
                    return {"text": json.dumps(_evolve_output(schema["properties"])), "cost_cents": "1"}
            lessons = {"schema_version": "app-autosaddler-reflection/v1", "lessons": []}
            return {"text": json.dumps(lessons), "cost_cents": "1"}
        if op == "propose":
            return self.propose(request["tree_id"])
        if op == "command":
            tree = dict(self.tree(request["tree_id"]))
            for path in shlex.split(request["command"])[3:]:
                tree.pop(path, None)
            return {"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False, "tree_id": self.store(tree)}
        if op == "put_files":
            files = {path: base64.b64decode(data) for path, data in request["files"].items()}
            return {"tree_id": self.store({**self.tree(request["base_tree_id"]), **files})}
        if op == "list_files":
            return {"paths": sorted(self.files)}
        if op == "read_file":
            data = self.tree(request["tree_id"]).get(request["path"])
            return {"data": None if data is None else base64.b64encode(data).decode("ascii")}
        if op == "evaluate":
            return {"score": _vowel_fraction(json.dumps(request["candidate"])), "info": {"feedback": "counted"}}
        return {}

    def tree(self, tree_id: str | None) -> dict[str, bytes]:
        """Find a tree's files.

        Args:
            tree_id: The tree, or ``None`` for an empty tree.

        Returns:
            The files of a tree this host wrote, else the seed tree's files.
        """
        if tree_id is None:
            return {}
        return self.trees.get(tree_id, self.files)

    def store(self, files: dict[str, bytes]) -> str:
        """Keep a new tree under the next id.

        Args:
            files: The tree's files.

        Returns:
            The new tree id.
        """
        tree_id = f"tree-{len(self.trees)}"
        self.trees[tree_id] = files
        return tree_id

    def propose(self, tree_id: str) -> dict[str, Any]:
        """Run the fake harness step over a session tree.

        Args:
            tree_id: The session tree.

        Returns:
            The new tree and the paths the step wrote.
        """
        tree = dict(self.tree(tree_id))
        properties = json.loads(tree[".autosaddler/session_output_schema.json"])["properties"]
        version = properties["schema_version"]["const"]
        changed = [".autosaddler/session_output.json"]
        if "changed_paths" in properties:
            self.patches += 1
            tree["src/app.py"] = f"x = {self.patches + 1}\n".encode()
            changed.append("src/app.py")
            output: dict[str, Any] = {"changed_paths": ["src/app.py"]}
        elif "updates" in properties:
            self.patches += 1
            names = properties["updates"]["properties"]
            output = {"updates": dict.fromkeys(names, "bcd" + "a" * (3 * self.patches))}
        else:
            output = _evolve_output(properties)
        if "parent_ids" not in output:
            output.update({"schema_version": version, "intent": "improve", "diagnosis": "too low"})
            output["expected_effect"] = "higher"
        tree[".autosaddler/session_output.json"] = json.dumps(output).encode()
        return {"tree_id": self.store(tree), "changed": changed, "deleted": []}


def _evolve_output(properties: dict[str, Any]) -> dict[str, Any]:
    """Pick the last offered parent, as a schema-valid evolve output.

    Args:
        properties: The evolve output schema's properties.

    Returns:
        The evolve session output.
    """
    parents = properties["parent_ids"]["items"]["enum"]
    return {
        "schema_version": properties["schema_version"]["const"],
        "parent_ids": [parents[-1]],
        "component_sources": {},
        "rationale": "continue",
    }


def _run_worker(
    python: str,
    folder: Path,
    payload: dict[str, Any],
    files: dict[str, bytes],
    wrapper: Path | None = None,
    host: _ReplayHost | None = None,
) -> Any:
    """Run the runner in worker mode as the engine does, against a fresh fake host.

    Args:
        python: An interpreter with the pinned upstream package.
        folder: The child's working folder.
        payload: The engine's payload.
        files: The seed tree's files.
        wrapper: A script that loads the runner from its first argument and runs its worker mode, or ``None``
            to run the runner itself.
        host: The fake host, or ``None`` for a ``_ReplayHost`` over ``files``.

    Returns:
        The requests in order, and the result document.
    """
    folder.mkdir()
    host = _ReplayHost(files) if host is None else host
    script = [] if wrapper is None else [str(wrapper)]
    child = subprocess.Popen(
        [python, "-s", "-P", *script, autosaddler_runner.__file__, autosaddler_runner.WORKER_FLAG],
        cwd=folder,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(folder), "LANG": "C.UTF-8", "PYTHONHASHSEED": "0"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert child.stdin is not None
    assert child.stdout is not None
    result: dict[str, Any] = {}
    # A hung child would block the read loop for ever; the timer stops it so the test fails instead.
    limit = threading.Timer(120.0, child.kill)
    limit.start()
    try:
        child.stdin.write(json.dumps(payload) + "\n")
        child.stdin.flush()
        for line in child.stdout:
            request = json.loads(line)
            host.requests.append(request)
            if request["op"] == "result":
                result = request["result"]
                break
            child.stdin.write(json.dumps(host.answer(request)) + "\n")
            child.stdin.flush()
        assert child.wait(timeout=60) == 0, child.stderr.read() if child.stderr else ""
    finally:
        limit.cancel()
        if child.poll() is None:
            child.kill()
            child.wait()
    return host.requests, result


class _FailedRunHost(_ReplayHost):
    """A fake host whose scorer reports a failed ``[run]`` entry, with no score, on case 0 for some versions."""

    def __init__(self, files: dict[str, bytes], seed_fails: bool) -> None:
        """Hold the seed tree's files and choose whether the seed fails too.

        Args:
            files: The seed tree's file bytes by path.
            seed_fails: Whether the seed's case 0 also fails.
        """
        super().__init__(files)
        self.seed_fails = seed_fails

    def answer(self, request: dict[str, Any]) -> dict[str, Any]:
        """Fail case 0 of every child, and of the seed when asked; answer the rest as the replay host does.

        Args:
            request: The runner's request.

        Returns:
            The reply.
        """
        failed = request["op"] == "evaluate" and request["example"]["id"] == 0
        if failed and (request["candidate"] != "bcd" or self.seed_fails):
            return {"score": None, "info": {"feedback": "Run failed: boom", "status": "run_failed"}}
        return super().answer(request)


@pytest.mark.parametrize("seed_fails", [False, True], ids=["seed-scored", "seed-fails"])
def test_a_worker_run_never_selects_or_scores_a_version_with_a_failed_run_case(
    tmp_path: Path, seed_fails: bool
) -> None:
    """In worker mode, a failed ``[run]`` case has no score: the run finishes and keeps the scored seed (SKY-751).

    Args:
        tmp_path: Pytest's temporary folder.
        seed_fails: Whether the seed also fails, so no version has a score.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    payload = {
        "engine_id": "autosaddler",
        "task": {
            "name": "autosaddler",
            "seed_candidate": "bcd",
            "objective": "maximize vowel density",
            "background": "",
            "train_set": [{"id": 0}, {"id": 1}],
        },
        "max_evals": 12,
        "max_iterations": 2,
        "stop_at_score": None,
        "repo": None,
    }
    host = _FailedRunHost({}, seed_fails)

    requests, result = _run_worker(python, tmp_path / "run", payload, {}, host=host)

    assert "error" not in result, result
    assert any(r["op"] == "evaluate" and r["candidate"] != "bcd" and r["example"]["id"] == 0 for r in requests)
    assert result["best_candidate"] == "bcd"
    expected = None if seed_fails else pytest.approx(_vowel_fraction(json.dumps("bcd")))
    assert result["best_score"] == expected
    assert result["metadata"]["selection"]["development_score"] == expected


_METRIC_ERROR = {"score": None, "info": {"error": "KeyError: 'x'", "status": "metric_error"}}
_RUN_FAILED = {"score": None, "info": {"feedback": "Run failed: boom", "status": "run_failed"}}


class _ScriptedScoreHost(_ReplayHost):
    """A fake host whose scorer answers some evaluations from a script, and the rest as the replay host does."""

    def __init__(self, score: Callable[[dict[str, Any]], dict[str, Any] | None]) -> None:
        """Hold the scoring script.

        Args:
            score: Gives the reply to an evaluate request, or ``None`` to score it by vowel density.
        """
        super().__init__({})
        self.score = score

    def answer(self, request: dict[str, Any]) -> dict[str, Any]:
        """Answer one request, and an evaluation from the script when it has a reply.

        Args:
            request: The runner's request.

        Returns:
            The reply.
        """
        reply = self.score(request) if request["op"] == "evaluate" else None
        return super().answer(request) if reply is None else reply


def _worker_payload(cases: int, max_evals: int = 12, max_iterations: int = 2) -> dict[str, Any]:
    """Build a worker payload for a text run from the seed ``bcd``.

    Args:
        cases: How many training examples the run has.
        max_evals: The evaluation budget.
        max_iterations: The iteration budget.

    Returns:
        The payload.
    """
    return {
        "engine_id": "autosaddler",
        "task": {
            "name": "autosaddler",
            "seed_candidate": "bcd",
            "objective": "maximize vowel density",
            "background": "",
            "train_set": [{"id": index} for index in range(cases)],
        },
        "max_evals": max_evals,
        "max_iterations": max_iterations,
        "stop_at_score": None,
        "repo": None,
    }


def test_a_worker_run_never_selects_a_version_with_a_metric_error(tmp_path: Path) -> None:
    """Upstream ranks a child with a metric error above the seed, but the run keeps the fully scored seed (SKY-751).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    host = _ScriptedScoreHost(
        lambda request: _METRIC_ERROR if request["example"]["id"] == 0 and request["candidate"] != "bcd" else None
    )

    requests, result = _run_worker(python, tmp_path / "run", _worker_payload(2), {}, host=host)

    assert "error" not in result, result
    # A child reached development, so upstream's ranking had a child to pick.
    assert any(r["op"] == "evaluate" and r["candidate"] != "bcd" and r["candidate_id"] is not None for r in requests)
    assert result["best_candidate"] == "bcd"
    expected = pytest.approx(_vowel_fraction(json.dumps("bcd")))
    assert result["best_score"] == expected
    assert result["metadata"]["selection"]["development_score"] == expected
    assert result["metadata"]["selection"]["selected_candidate_id"] == result["metadata"]["selected_candidate_id"]
    task = SimpleNamespace(seed_candidate="bcd", str_mode=True)
    assert autosaddler._result(result, task, SimpleNamespace(used=0)).best_candidate == "bcd"


def test_a_worker_run_where_no_version_has_a_score_fails_clearly(tmp_path: Path) -> None:
    """With a metric error on one case for every version, the seed included, the run fails with a clear error.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    host = _ScriptedScoreHost(lambda request: _METRIC_ERROR if request["example"]["id"] == 0 else None)

    _requests, result = _run_worker(python, tmp_path / "run", _worker_payload(2), {}, host=host)

    assert "error" not in result, result
    assert result["best_candidate"] != "bcd"
    assert result["best_score"] is None
    task = SimpleNamespace(seed_candidate="bcd", str_mode=True)
    with pytest.raises(ServiceError, match="fully evaluated candidate"):
        autosaddler._result(result, task, SimpleNamespace(used=0))


def test_a_worker_run_rejects_a_child_with_a_failed_run_case_in_training(tmp_path: Path) -> None:
    """A child that fails a ``[run]`` entry in training never passes acceptance, even if it scores high elsewhere.

    The seed has a metric error on case 0 and a score on case 1. The child fails ``[run]`` on case 0 and wins
    on case 1, the only case both versions score, so a comparison over the matched cases would accept it
    (SKY-751).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")

    def score(request: dict[str, Any]) -> dict[str, Any] | None:
        """On case 0, give the seed a metric error and each child a failed ``[run]`` entry.

        Args:
            request: The evaluate request.

        Returns:
            The reply, or ``None`` to score by vowel density.
        """
        if request["example"]["id"] != 0:
            return None
        return _METRIC_ERROR if request["candidate"] == "bcd" else _RUN_FAILED

    requests, result = _run_worker(python, tmp_path / "run", _worker_payload(2), {}, host=_ScriptedScoreHost(score))

    assert "error" not in result, result
    children = [r for r in requests if r["op"] == "evaluate" and r["candidate"] != "bcd"]
    assert any(r["example"]["id"] == 1 for r in children)
    # Only an accepted child reaches development, which gives it a version number.
    assert all(r["candidate_id"] is None for r in children)
    assert result["best_candidate"] == "bcd"


def test_a_worker_run_never_offers_a_version_that_failed_in_development_as_a_parent(tmp_path: Path) -> None:
    """A child that fails a ``[run]`` entry on a development-only case drops out of later parent choices (SKY-751).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    # The training batch is cases 0 and 1, so case 2 fails only in development.
    host = _ScriptedScoreHost(
        lambda request: _RUN_FAILED if request["example"]["id"] == 2 and request["candidate"] != "bcd" else None
    )

    requests, result = _run_worker(python, tmp_path / "run", _worker_payload(3, 40, 3), {}, host=host)

    assert "error" not in result, result
    assert any(r["op"] == "evaluate" and r["candidate"] != "bcd" and r["candidate_id"] is not None for r in requests)
    offers = [
        schema["properties"]["parent_ids"]["items"]["enum"]
        for r in requests
        if r["op"] == "propose"
        for schema in [json.loads(host.trees[r["tree_id"]][".autosaddler/session_output_schema.json"])]
        if "parent_ids" in schema["properties"]
    ]
    assert len(offers) >= 2
    assert all(len(offer) == 1 for offer in offers)
    assert result["best_candidate"] == "bcd"


@pytest.mark.parametrize("repository", [False, True], ids=["text", "repository"])
def test_a_worker_run_and_its_replay_send_the_same_requests(tmp_path: Path, repository: bool) -> None:
    """Run the worker mode twice with the same replies: the two request streams and results are the same.

    Args:
        tmp_path: Pytest's temporary folder.
        repository: Whether the run optimizes a repository rather than a text.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    files = {"README.md": b"hi\n", "src/app.py": b"x = 1\n"}
    payload = {
        "engine_id": "autosaddler",
        "task": {
            "name": "autosaddler",
            "seed_candidate": None if repository else "bcd",
            "objective": "maximize vowel density",
            "background": "",
            "train_set": [{"id": 0}, {"id": 1}],
        },
        "max_evals": 12,
        "max_iterations": 2,
        "stop_at_score": None,
        "repo": {"tree_id": "seed", "editable_paths": ["src"], "readonly_paths": [], "constrained": False}
        if repository
        else None,
    }

    host = _ReplayHost(files)
    first, first_result = _run_worker(python, tmp_path / "first", payload, files, host=host)
    second, second_result = _run_worker(python, tmp_path / "second", payload, files)

    assert "error" not in first_result, first_result
    assert first == second
    assert first_result == second_result
    ops = [request["op"] for request in first]
    proposes = [request for request in first if request["op"] == "propose"]
    assert len(proposes) >= 2
    assert "model" in ops
    assert "evaluate" in ops
    if repository:
        assert ops[:2] == ["list_files", "read_file"]
        # A repository diagnosis edits src/app.py, and the scorer gets that edit in the version's patch.
        assert any("src/app.py" in json.dumps(r["candidate"]) for r in first if r["op"] == "evaluate")
        # A repository evolve only picks parents, so it is one model call and never a harness step.
        assert any("parent_ids" in r["prompt"][-1]["content"] for r in first if r["op"] == "model")
        session_schemas = [host.trees[r["tree_id"]][".autosaddler/session_output_schema.json"] for r in proposes]
        assert session_schemas
        assert not any(b"parent_ids" in schema for schema in session_schemas)


# Upstream's default session timeout is 30 s; the child lowers it so that a slow model step trips it fast.
_SLOW_STEP_SECONDS = 2.0


class _SlowHost(_ReplayHost):
    """A fake worker host whose first harness step ends later than a short session timeout."""

    def answer(self, request: dict[str, Any]) -> dict[str, Any]:
        """Answer one request, and wait before the first harness step's reply.

        Args:
            request: The runner's request.

        Returns:
            The reply.
        """
        if request["op"] == "propose" and not getattr(self, "waited", False):
            self.waited = True
            time.sleep(_SLOW_STEP_SECONDS)
        return super().answer(request)


_SHORT_TIMEOUT_WORKER = """
import importlib.util, sys

spec = importlib.util.spec_from_file_location("autosaddler_runner", sys.argv[1])
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class ShortTimeoutEngine(runner.AutoSaddlerEngine):
    def __init__(self, *args, diagnosis_patch_timeout_seconds=0.5, **kwargs):
        super().__init__(*args, diagnosis_patch_timeout_seconds=diagnosis_patch_timeout_seconds, **kwargs)


runner.AutoSaddlerEngine = ShortTimeoutEngine
sys.exit(runner.worker_main())
"""


def test_a_slow_harness_step_does_not_time_out_its_session(tmp_path: Path) -> None:
    """A harness step slower than upstream's default session timeout ends as in a fast run, with no retry.

    A session timeout runs on the real clock, so it would make a live run and its replay differ.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    script = tmp_path / "short_timeout_worker.py"
    script.write_text(_SHORT_TIMEOUT_WORKER, encoding="utf-8")
    payload = {
        "engine_id": "autosaddler",
        "task": {
            "name": "autosaddler",
            "seed_candidate": "bcd",
            "objective": "maximize vowel density",
            "background": "",
            "train_set": [{"id": 0}, {"id": 1}],
        },
        "max_evals": 12,
        "max_iterations": 1,
        "stop_at_score": None,
        "repo": None,
    }

    fast, fast_result = _run_worker(python, tmp_path / "fast", payload, {}, script)
    slow, slow_result = _run_worker(python, tmp_path / "slow", payload, {}, script, _SlowHost({}))

    assert "error" not in slow_result, slow_result
    assert slow == fast
    assert slow_result == fast_result


def test_the_worker_engine_gets_the_same_long_session_timeouts_in_each_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each session kind gets one fixed timeout far above any model step, so no session times out on the clock.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream names, absent from this interpreter, and the working folder.
    """
    for name in (
        "as_domain",
        "as_ports",
        "as_policies",
        "as_assets",
        "LocalRunStore",
        "ComponentMapHarnessSpace",
        "BaseAgentProvider",
        "WorkspaceRenderer",
        "composition_record",
    ):
        monkeypatch.setattr(autosaddler_runner, name, mock.MagicMock())
    received: list[dict[str, Any]] = []

    class Stop(BaseException):
        """Ends the run once the engine is built."""

    def build(**kwargs: Any) -> Any:
        """Record the engine's arguments and stop.

        Args:
            **kwargs: The engine's arguments.

        Raises:
            Stop: Always.
        """
        received.append(kwargs)
        raise Stop

    monkeypatch.setattr(autosaddler_runner, "AutoSaddlerEngine", build)
    monkeypatch.chdir(tmp_path)
    payload = {
        "engine_id": "autosaddler",
        "task": {"seed_candidate": "bcd", "objective": "", "background": "", "train_set": [{"id": 0}]},
        "max_evals": 2,
        "repo": None,
    }

    for _ in range(2):
        with pytest.raises(Stop):
            autosaddler_runner.execute_worker(payload, _channel()[0])

    timeouts = [
        {key: value for key, value in kwargs.items() if key.endswith("_timeout_seconds")} for kwargs in received
    ]
    assert timeouts[0] == timeouts[1]
    assert sorted(timeouts[0]) == [
        "diagnosis_patch_timeout_seconds",
        "reflection_timeout_seconds",
        "selection_timeout_seconds",
    ]
    assert min(timeouts[0].values()) >= 7 * 24 * 3600


def _scripted_payload(seed: str, train_set: list[dict[str, str]], val_set: list[dict[str, str]]) -> dict[str, Any]:
    """Build a runner payload whose proposer the wrapper replaces with the scripted provider.

    Args:
        seed: Seed candidate text.
        train_set: Training examples.
        val_set: Validation examples.

    Returns:
        The payload.
    """
    return {
        "nonce": "testnonce",
        "engine_id": "autosaddler",
        "model": "claude-test",
        "sandbox": False,
        "max_token_cost": 0.05,
        "max_evals": 12,
        "max_concurrency": 1,
        "max_iterations": 2,
        "timeout_seconds": 60,
        "source": native_runtime.AUTOSADDLER_REVISION,
        "proposer": {"harness": "custom", "model": "claude-test", "price": {"input": 0.0, "output": 0.0}},
        "task": {
            "name": "test",
            "seed_candidate": seed,
            "objective": "maximize vowel density",
            "train_set": train_set,
            "val_set": val_set,
        },
    }


def _run_scripted(
    tmp_path: Path, python: str, payload: dict[str, Any], respond: Callable[[str, str], dict[str, Any]]
) -> tuple[dict[str, Any], list[tuple[str, str]], list[dict[str, Any]]]:
    """Run the runner under the scripted wrapper and answer each scorer request as the parent does.

    Args:
        tmp_path: Working folder of the run.
        python: Interpreter with the pinned upstream package.
        payload: Runner payload.
        respond: Builds the parent's response from the candidate and the example id.

    Returns:
        The runner result, each scored ``(candidate, example id)`` pair, and the progress events.
    """
    (tmp_path / "rpc").mkdir()
    (tmp_path / "wrapper.py").write_text(_WRAPPER)
    (tmp_path / "input.json").write_text(json.dumps(payload))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONUNBUFFERED": "1"}
    process = subprocess.Popen(
        [python, "wrapper.py", "input.json", autosaddler_runner.__file__],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    scored: list[tuple[str, str]] = []
    progress: list[dict[str, Any]] = []
    try:
        for line in process.stdout:
            if line.startswith("APP_NATIVE_PROGRESS testnonce "):
                progress.append(json.loads(line.split(" ", 2)[2]))
            if not line.startswith("APP_NATIVE_RPC testnonce "):
                continue
            request = json.loads(line.split(" ", 2)[2])
            scored.append((request["candidate"], request["example"]["id"]))
            response = respond(request["candidate"], request["example"]["id"])
            (tmp_path / "rpc" / f"{request['id']}.json").write_text(json.dumps(response))
        stderr = process.stderr.read()
        result_file = tmp_path / "native_result.json"
        assert process.wait(timeout=60) == 0, (result_file.read_text() if result_file.exists() else "") + stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    result = json.loads((tmp_path / "native_result.json").read_text())
    assert "error" not in result, result
    return result, scored, progress


def test_runner_climbs_with_upstream_engine_and_reports_usage(tmp_path: Path) -> None:
    """Run the pinned upstream loop end to end: sessions, parent scoring, acceptance and artifacts.

    Args:
        tmp_path: Folder for the runner files and the run store.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    payload = _scripted_payload("bcd", [{"id": "a"}, {"id": "b"}], [{"id": "c"}])

    result, scored, progress = _run_scripted(
        tmp_path,
        python,
        payload,
        lambda candidate, _example: {"score": _vowel_fraction(candidate), "info": {"feedback": "counted"}},
    )

    assert result["best_candidate"] == "bcdaaaaaa"
    assert result["best_score"] == pytest.approx(_vowel_fraction("bcdaaaaaa"))
    assert result["total_evals"] == len(scored)
    # Both upstream splits come from the training examples; the runner does not read ``val_set``.
    assert {example for _, example in scored} == {"a", "b"}
    assert result["metadata"]["iterations"] == 2
    sessions = (tmp_path / "sessions.log").read_text().split()
    assert sessions.count("diagnose_patch") == 2
    assert result["usage_by_model"]["claude-test"]["total_tokens"] == 8 * len(sessions)
    assert result["usage_complete"] is True
    assert (tmp_path / "native_artifacts.tar.gz.b64").stat().st_size > 0
    assert (tmp_path / "autosaddler-run" / "result.json").exists()
    cases = [event for event in progress if event.get("event") == "case_scored"]
    versions = [event for event in progress if "candidate" in event]
    assert versions
    assert [event["candidate_id"] for event in versions] == list(range(len(versions)))
    assert all(len(event["per_example"]) == cases[0]["total"] for event in versions)
    assert {event["candidate_id"] for event in cases} == set(range(len(versions)))
    assert all(event["example_id"].isdigit() and event["total"] >= 1 for event in cases)


@pytest.mark.parametrize(
    ("seed_crashes", "crashed_cases"),
    [(False, {"b"}), (True, {"b"}), (True, {"a", "b"})],
    ids=["child-crashes", "every-version-crashes", "every-case-crashes"],
)
def test_upstream_run_finishes_when_a_train_case_crashes(
    tmp_path: Path, seed_crashes: bool, crashed_cases: set[str]
) -> None:
    """A crashed case gets upstream's floor: the run finishes, keeps the scored seed, never shows the floor (SKY-751).

    Args:
        tmp_path: Working folder of the run.
        seed_crashes: Whether the seed also crashes, so no version scores every case.
        crashed_cases: Cases that crash. On every case, upstream sums several floors.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    seed = "bcde"

    def respond(candidate: str, example: str) -> dict[str, Any]:
        """Crash every child, and the seed when asked, on the crashed cases; score the rest by vowel density.

        Args:
            candidate: Candidate text.
            example: Example id.

        Returns:
            The parent's response.
        """
        if example in crashed_cases and (candidate != seed or seed_crashes):
            return {"score": None, "info": {"feedback": "Run failed: boom", "status": "run_failed"}}
        return {"score": _vowel_fraction(candidate), "info": {"feedback": "counted"}}

    result, scored, progress = _run_scripted(
        tmp_path, python, _scripted_payload(seed, [{"id": "a"}, {"id": "b"}], []), respond
    )

    assert any(candidate != seed and example in crashed_cases for candidate, example in scored)
    assert result["best_candidate"] == seed
    expected = None if seed_crashes else pytest.approx(_vowel_fraction(seed))
    assert result["best_score"] == expected
    assert result["metadata"]["selection"]["development_score"] == expected
    shown = [event["score"] for event in progress if "score" in event]
    shown += [score for event in progress for _, score in event.get("per_example", [])]
    assert all(0.0 <= score <= 1.0 for score in shown)


@pytest.mark.parametrize(("info", "offered"), [({"error": "KeyError: 'x'"}, 2), ({"status": "run_failed"}, 1)])
def test_only_a_failed_run_case_keeps_a_version_out_of_the_evolve_parents(
    tmp_path: Path, info: dict[str, Any], offered: int
) -> None:
    """In a full run, only a failed ``[run]`` case keeps a version out of the evolve parents (SKY-751).

    Args:
        tmp_path: Working folder of the run.
        info: The parent's side info for the child's unscored development case.
        offered: How many versions the last evolve session offers as parents.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    seed = "bcd"

    def respond(candidate: str, example: str) -> dict[str, Any]:
        """Give every child no score on case "c", outside the training batch; score the rest by vowel density.

        Args:
            candidate: Candidate text.
            example: Example id.

        Returns:
            The parent's response.
        """
        if example == "c" and candidate != seed:
            return {"score": None, "info": info}
        return {"score": _vowel_fraction(candidate), "info": {"feedback": "counted"}}

    cases = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    _run_scripted(tmp_path, python, _scripted_payload(seed, cases, []), respond)

    offers = [json.loads(line) for line in (tmp_path / "evolve.log").read_text().splitlines()]
    assert len(offers[-1]) == offered


def test_runner_drives_upstream_through_a_configured_harness(tmp_path: Path) -> None:
    """Run the pinned upstream loop with a non-Claude harness rendered into the workspace by upstream.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    (tmp_path / "rpc").mkdir()
    agent = tmp_path / "agent.py"
    agent.write_text(
        "import json, os, pathlib\n"
        "assert pathlib.Path('AGENTS.md').read_text() and pathlib.Path(os.environ['ASCENT_TASK']).read_text()\n"
        "schema = pathlib.Path('.autosaddler/session_output_schema.json').read_text()\n"
        "context = json.loads(pathlib.Path('.autosaddler/session_context.json').read_text())\n"
        "if 'diagnosis' in schema:\n"
        "    kind = 'diagnose_patch'\n"
        "    components = json.loads(pathlib.Path('candidate.json').read_text())\n"
        "    output = {'schema_version': 'app-autosaddler-diagnosis/v1', 'intent': 'add vowels',"
        " 'diagnosis': 'too few vowels', 'expected_effect': 'higher density',"
        " 'updates': {name: text + 'aaa' for name, text in components.items()}}\n"
        "elif 'evolution' in schema:\n"
        "    kind = 'evolve'\n"
        "    output = {'schema_version': 'app-autosaddler-evolution/v1', 'parent_ids': [context['candidate_ids'][-1]],"
        " 'component_sources': {}, 'rationale': 'continue'}\n"
        "else:\n"
        "    kind = 'reflect'\n"
        "    output = {'schema_version': 'app-autosaddler-reflection/v1', 'lessons': []}\n"
        "pathlib.Path('.autosaddler/session_output.json').write_text(json.dumps(output))\n"
        "with (pathlib.Path.home() / 'sessions.log').open('a') as log: log.write(kind + '\\n')\n"
        "print('done')\n"
    )
    payload = {
        "nonce": "testnonce",
        "engine_id": "autosaddler",
        "model": "claude-test",
        "sandbox": False,
        "max_token_cost": 0.05,
        "max_evals": 12,
        "max_concurrency": 1,
        "max_iterations": 2,
        "timeout_seconds": 60,
        "source": native_runtime.AUTOSADDLER_REVISION,
        "proposer": {
            "harness": "custom",
            "run_command": f'"{python}" "{agent}"',
            "instructions_file": "AGENTS.md",
            "output_format": "plain",
            "files": {},
            "env": {},
            "model": "claude-test",
            "price": {"input": 0.0, "output": 0.0},
        },
        "task": {
            "name": "test",
            "seed_candidate": "bcd",
            "objective": "maximize vowel density",
            "train_set": [{"id": "a"}, {"id": "b"}],
            "val_set": [{"id": "c"}],
        },
    }
    (tmp_path / "input.json").write_text(json.dumps(payload))
    # The sandbox ships only the runner and the bridge; running from the package
    # directory would shadow upstream ``autosaddler`` with Skynet's engine module.
    for name, text in _runner_files().items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONUNBUFFERED": "1"}
    process = subprocess.Popen(
        [python, "autosaddler_runner.py", "input.json"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for line in process.stdout:
            if not line.startswith("APP_NATIVE_RPC testnonce "):
                continue
            request = json.loads(line.split(" ", 2)[2])
            response = {"score": _vowel_fraction(request["candidate"]), "info": {"feedback": "counted"}}
            (tmp_path / "rpc" / f"{request['id']}.json").write_text(json.dumps(response))
        stderr = process.stderr.read()
        result_file = tmp_path / "native_result.json"
        assert process.wait(timeout=60) == 0, (result_file.read_text() if result_file.exists() else "") + stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    result = json.loads((tmp_path / "native_result.json").read_text())
    assert "error" not in result, result
    assert result["best_candidate"] == "bcdaaaaaa"
    assert result["metadata"]["iterations"] == 2
    assert "type: custom" in (tmp_path / "autosaddler-run" / "resolved_config.yaml").read_text()
    sessions = (tmp_path / "sessions.log").read_text().split()
    assert sessions.count("diagnose_patch") == 2
    assert list((tmp_path / ".app-bridge").iterdir())


def test_runner_evolves_repository_versions_scored_by_the_parent(tmp_path: Path) -> None:
    """Each version is a real checkout the agent edits; the parent scores its patch and the best comes back.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    (tmp_path / "rpc").mkdir()
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src" / "app.py").write_text("x = 1\n")
    (source / "README.md").write_text("hi\n")
    archive = tmp_path / "tree.tgz"
    subprocess.run(["tar", "-czf", str(archive), "-C", str(source), "."], check=True)
    chunks = []
    for index, chunk in enumerate(repo_tree.archive_chunks(archive)):
        chunks.append(str(tmp_path / f"tree.{index}.b64"))
        Path(chunks[-1]).write_text(chunk)
    agent = tmp_path / "agent.py"
    agent.write_text(
        "import json, pathlib\n"
        "schema = pathlib.Path('.autosaddler/session_output_schema.json').read_text()\n"
        "context = json.loads(pathlib.Path('.autosaddler/session_context.json').read_text())\n"
        "if 'diagnosis' in schema:\n"
        "    kind = 'diagnose_patch'\n"
        "    assert context['mutation_scope'] == ['src'] and context['readonly_paths'] == []\n"
        "    assert pathlib.Path('README.md').read_text() == 'hi\\n'\n"
        "    app = pathlib.Path('src/app.py')\n"
        "    app.write_text(app.read_text() + 'better\\n')\n"
        "    output = {'schema_version': 'app-autosaddler-diagnosis/v1', 'intent': 'improve',"
        " 'diagnosis': 'not better yet', 'expected_effect': 'higher score', 'changed_paths': ['src/app.py']}\n"
        "elif 'evolution' in schema:\n"
        "    kind = 'evolve'\n"
        "    output = {'schema_version': 'app-autosaddler-evolution/v1', 'parent_ids': [context['candidate_ids'][-1]],"
        " 'component_sources': {}, 'rationale': 'continue'}\n"
        "else:\n"
        "    kind = 'reflect'\n"
        "    output = {'schema_version': 'app-autosaddler-reflection/v1', 'lessons': []}\n"
        "pathlib.Path('.autosaddler/session_output.json').write_text(json.dumps(output))\n"
        "with (pathlib.Path.home() / 'sessions.log').open('a') as log: log.write(kind + '\\n')\n"
        "print('done')\n"
    )
    payload = {
        "nonce": "testnonce",
        "engine_id": "autosaddler",
        "model": "claude-test",
        "sandbox": False,
        "max_token_cost": 0.05,
        "max_evals": 12,
        "max_concurrency": 1,
        "max_iterations": 2,
        "timeout_seconds": 60,
        "source": native_runtime.AUTOSADDLER_REVISION,
        "proposer": {
            "harness": "custom",
            "run_command": f'"{python}" "{agent}"',
            "instructions_file": "GUIDE.md",
            "output_format": "plain",
            "files": {"harness.json": "__ASCENT_MODEL_KEY__"},
            "env": {},
            "model": "claude-test",
            "price": {"input": 0.0, "output": 0.0},
        },
        "repo": {"chunks": chunks, "editable_paths": ["."], "readonly_paths": []},
        "task": {
            "name": "test",
            "seed_candidate": "",
            "objective": "make it better",
            "train_set": [{"id": "a"}, {"id": "b"}],
            "val_set": [{"id": "c"}],
        },
    }
    payload["repo"]["editable_paths"] = ["src"]
    (tmp_path / "input.json").write_text(json.dumps(payload))
    for name, text in _runner_files().items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "PYTHONUNBUFFERED": "1",
        "APP_PROPOSER_API_KEY": "sk-secret-test",
    }
    process = subprocess.Popen(
        [python, "autosaddler_runner.py", "input.json"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    scored: list[str] = []
    try:
        for line in process.stdout:
            if not line.startswith("APP_NATIVE_RPC testnonce "):
                continue
            request = json.loads(line.split(" ", 2)[2])
            scored.append(request["candidate"])
            response = {"score": min(1.0, request["candidate"].count("+better") / 2), "info": {"feedback": "ok"}}
            (tmp_path / "rpc" / f"{request['id']}.json").write_text(json.dumps(response))
        stderr = process.stderr.read()
        result_file = tmp_path / "native_result.json"
        assert process.wait(timeout=60) == 0, (result_file.read_text() if result_file.exists() else "") + stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    result = json.loads((tmp_path / "native_result.json").read_text())
    assert "error" not in result, result
    assert scored[0] == ""
    assert all(repo_tree.patch_paths(patch) in ([], ["src/app.py"]) for patch in scored)
    assert result["best_candidate"].count("+better") == 2
    assert repo_tree.patch_paths(result["best_candidate"]) == ["src/app.py"]
    assert result["best_score"] == 1.0
    assert result["metadata"]["iterations"] == 2
    assert (tmp_path / "sessions.log").read_text().split().count("diagnose_patch") == 2


def _channel(*replies: dict[str, Any]) -> tuple[autosaddler_runner.WorkerChannel, io.StringIO]:
    """Build a channel whose worker gives fixed replies, and keep what it sends.

    Args:
        *replies: The worker's replies, in order.

    Returns:
        The channel and its request stream.
    """
    writer = io.StringIO()
    reader = io.StringIO("".join(json.dumps(reply) + "\n" for reply in replies))
    return autosaddler_runner.WorkerChannel(reader, writer), writer


def _requests(writer: io.StringIO) -> list[dict[str, Any]]:
    """Read the requests that a channel sent.

    Args:
        writer: The channel's request stream.

    Returns:
        The requests, in order.
    """
    return [json.loads(line) for line in writer.getvalue().splitlines()]


def _plain_outcomes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the upstream outcome types, absent from this interpreter, with plain dictionaries.

    Args:
        monkeypatch: The pytest patcher.
    """
    monkeypatch.setattr(autosaddler_runner, "SessionUsage", lambda **fields: fields)
    monkeypatch.setattr(
        autosaddler_runner, "TransportOutcome", lambda raw_response, usage: {"text": raw_response, "usage": usage}
    )


def test_a_call_sends_one_sorted_line_and_reads_one_reply() -> None:
    """A request is one JSON line with sorted keys, so its text is the same in a resume."""
    channel, writer = _channel({"text": "hi"})

    assert channel.call("propose", tree_id="t", task="p") == {"text": "hi"}
    assert writer.getvalue() == '{"op": "propose", "task": "p", "tree_id": "t"}\n'


def test_a_closed_channel_stops_the_run() -> None:
    """When the worker closes the channel, upstream gets a stop that no retry catches."""
    channel, _ = _channel()

    with pytest.raises(autosaddler_runner.EvaluationStopped):
        channel.call("model", prompt="p")


def test_an_evaluation_counts_and_a_spent_budget_stops_every_later_one() -> None:
    """A scored case counts, a missing score is NaN, and a budget stop is final with no new request."""
    channel, writer = _channel(
        {"score": 0.5, "info": {"feedback": "ok"}},
        {"score": None, "info": {}},
        {"error": "spent", "stop_reason": "budget_reached"},
    )

    assert channel.evaluate("a", {"id": 0}, 3) == (0.5, {"feedback": "ok"})
    assert math.isnan(channel.evaluate("b")[0])
    with pytest.raises(autosaddler_runner.BudgetStopped, match="spent"):
        channel.evaluate("c")
    with pytest.raises(autosaddler_runner.BudgetStopped):
        channel.evaluate("d")

    assert channel.total_evals == 2
    assert [request["candidate"] for request in _requests(writer)] == ["a", "b", "c"]
    assert _requests(writer)[0] == {"op": "evaluate", "candidate": "a", "example": {"id": 0}, "candidate_id": 3}


def test_an_evaluation_error_that_is_no_budget_stop_is_a_plain_stop() -> None:
    """Any other refusal stops the run, but not as a spent budget."""
    channel, _ = _channel({"error": "metric broke"})

    with pytest.raises(autosaddler_runner.EvaluationStopped) as caught:
        channel.evaluate("a")

    assert type(caught.value) is autosaddler_runner.EvaluationStopped


def test_files_go_to_the_tree_store_as_base64() -> None:
    """Tree writes and reads carry bytes as base64, and a refused write is a value error."""
    channel, writer = _channel({"tree_id": "t2"}, {"data": "aGk="}, {"data": None}, {"error": "ValueError: bad"})

    assert channel.put_files({"b": b"\x00", "a": b"hi"}, "t1") == "t2"
    assert channel.read_file("t2", "a") == b"hi"
    assert channel.read_file("t2", "c") is None
    with pytest.raises(ValueError, match="bad"):
        channel.put_files({"..": b""}, None)

    assert _requests(writer)[0] == {"op": "put_files", "files": {"a": "aGk=", "b": "AA=="}, "base_tree_id": "t1"}
    assert _requests(writer)[1] == {"op": "read_file", "tree_id": "t2", "path": "a"}


def test_scrub_hides_the_process_folder_and_clock_times(tmp_path: Path) -> None:
    """A prompt names no folder or time that differs between a run and its resume.

    Args:
        tmp_path: The process folder that the prompt must not name.
    """
    text = f"see {tmp_path}/a.txt at 2026-11-17T10:20:30.5+00:00 and 2026-11-17 10:20:30Z"

    assert autosaddler_runner.scrub(text, tmp_path) == "see /work/a.txt at <time> and <time>"


def test_seeded_ids_are_the_same_in_each_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run and its resume make the same ``uuid4`` ids and random values.

    Args:
        monkeypatch: Restores ``uuid.uuid4`` after the test.
    """
    monkeypatch.setattr(uuid, "uuid4", uuid.uuid4)
    autosaddler_runner.seed_ids()
    first = [uuid.uuid4(), uuid.uuid4(), random.random()]
    autosaddler_runner.seed_ids()
    second = [uuid.uuid4(), uuid.uuid4(), random.random()]

    assert first == second
    assert first[0] != first[1]
    assert first[0].version == 4


def test_a_module_that_imported_uuid4_by_name_gets_the_seeded_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """Upstream's engine does ``from uuid import uuid4`` before the runner seeds the ids; it gets them too.

    Args:
        monkeypatch: Restores ``uuid.uuid4`` and removes the stand-in module after the test.
    """
    monkeypatch.setattr(uuid, "uuid4", uuid.uuid4)
    module = ModuleType("upstream_engine_stand_in")
    module.uuid4 = uuid.uuid4  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)

    autosaddler_runner.seed_ids()
    first = module.uuid4()  # type: ignore[attr-defined]
    autosaddler_runner.seed_ids()

    assert module.uuid4() == first  # type: ignore[attr-defined]


def test_upstream_modules_get_a_counted_clock_and_others_keep_the_real_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Upstream's event times, wall seconds and git commit times are the same in a run and its resume.

    Args:
        monkeypatch: Adds the stand-in modules and the git date variables, and removes them after the test.
    """

    def read(module: ModuleType) -> list[object]:
        """Read two event times and two wall clock values from a stand-in module.

        Args:
            module: The stand-in module.

        Returns:
            The values in the order they were read.
        """
        return [
            module.datetime.now(UTC).isoformat(),  # type: ignore[attr-defined]
            module.time.monotonic(),  # type: ignore[attr-defined]
            module.datetime.now(UTC).isoformat(),  # type: ignore[attr-defined]
            module.time.monotonic(),  # type: ignore[attr-defined]
        ]

    monkeypatch.delenv("GIT_AUTHOR_DATE", raising=False)
    monkeypatch.delenv("GIT_COMMITTER_DATE", raising=False)
    runs = []
    for _ in range(2):
        upstream = ModuleType("autosaddler.v2.core.stand_in")
        other = ModuleType("not_autosaddler")
        for module in (upstream, other):
            module.time = time  # type: ignore[attr-defined]
            module.datetime = datetime  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, module.__name__, module)
        autosaddler_runner.fix_clocks()
        runs.append(read(upstream))
        assert other.time is time  # type: ignore[attr-defined]
        assert other.datetime is datetime  # type: ignore[attr-defined]

    assert runs[0] == runs[1]
    assert runs[0] == ["2000-01-01T00:00:00+00:00", 1.0, "2000-01-01T00:00:02+00:00", 3.0]
    assert os.environ["GIT_AUTHOR_DATE"] == os.environ["GIT_COMMITTER_DATE"] == "2000-01-01T00:00:00+00:00"


def test_upstream_modules_get_a_counted_clock_for_every_clock_they_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wall time, counters, ns clocks, ``utcnow``, ``today`` and a bound ``datetime`` module all count.

    Args:
        monkeypatch: Adds the stand-in modules and the git date variables, and removes them after the test.
    """
    datetime_module = sys.modules["datetime"]

    def read(module: ModuleType) -> list[object]:
        """Read each clock once from a stand-in module.

        Args:
            module: The stand-in module.

        Returns:
            The values in the order they were read.
        """
        names: Any = module
        return [
            names.time.time(),
            names.time.perf_counter(),
            names.time.time_ns(),
            names.time.monotonic_ns(),
            names.time.perf_counter_ns(),
            names.datetime.utcnow().isoformat(),
            names.datetime.today().isoformat(),
            names.datetime_module.datetime.now(UTC).isoformat(),
            names.monotonic(),
        ]

    monkeypatch.delenv("GIT_AUTHOR_DATE", raising=False)
    monkeypatch.delenv("GIT_COMMITTER_DATE", raising=False)
    runs = []
    for _ in range(2):
        upstream = ModuleType("autosaddler.v2.core.stand_in")
        names: Any = upstream
        names.time, names.datetime, names.datetime_module, names.monotonic = (
            time,
            datetime,
            datetime_module,
            time.monotonic,
        )
        monkeypatch.setitem(sys.modules, upstream.__name__, upstream)
        autosaddler_runner.fix_clocks()
        runs.append(read(upstream))

    start = datetime(2000, 1, 1, tzinfo=UTC).timestamp()
    assert runs[0] == runs[1]
    assert runs[0] == [
        start,
        1.0,
        int((start + 2) * 1e9),
        3_000_000_000,
        4_000_000_000,
        "2000-01-01T00:00:05",
        "2000-01-01T00:00:06",
        "2000-01-01T00:00:07+00:00",
        8.0,
    ]
    assert time.monotonic() > 8.0


def test_the_real_upstream_modules_hold_no_real_clock_after_the_patch(tmp_path: Path) -> None:
    """After ``fix_clocks``, no pinned upstream module holds the real ``time``, ``datetime`` or a clock function.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    probe = (
        "import datetime, importlib.util, sys, time\n"
        "spec = importlib.util.spec_from_file_location('autosaddler_runner', sys.argv[1])\n"
        "runner = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(runner)\n"
        "runner.fix_clocks()\n"
        "real = (time, datetime, datetime.datetime, time.time, time.monotonic, time.perf_counter, time.time_ns)\n"
        "held = sorted(\n"
        "    f'{name}.{key}' for name, module in sys.modules.items() if name.split('.')[0] == 'autosaddler'\n"
        "    for key, value in vars(module).items() if any(value is clock for clock in real)\n"
        ")\n"
        "assert not held, held\n"
    )
    script = tmp_path / "probe.py"
    script.write_text(probe, encoding="utf-8")

    done = subprocess.run(
        [python, "-s", "-P", str(script), autosaddler_runner.__file__],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "LANG": "C.UTF-8", "PYTHONHASHSEED": "0"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 0, done.stderr


def _session(tmp_path: Path) -> Path:
    """Build a rendered session workspace with an instruction file, a skill and a session file.

    Args:
        tmp_path: The process folder.

    Returns:
        The session workspace.
    """
    workspace = tmp_path / "session"
    (workspace / ".autosaddler").mkdir(parents=True)
    (workspace / ".autosaddler" / "INSTRUCTIONS.md").write_text(f"Work in {workspace}.")
    (workspace / ".autosaddler" / "session_context.json").write_text("{}")
    (workspace / ".agents" / "skills" / "s").mkdir(parents=True)
    (workspace / ".agents" / "skills" / "s" / "SKILL.md").write_text("skill")
    return workspace


def test_a_session_runs_as_one_harness_step_and_brings_its_files_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The workspace goes up as a tree, one propose request runs the agent, and its files come back.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream outcome types.
    """
    _plain_outcomes(monkeypatch)
    workspace = _session(tmp_path)
    (workspace / "old.txt").write_text("old")
    output = workspace / ".autosaddler" / "session_output.json"
    channel, writer = _channel(
        {"tree_id": "t1"},
        {
            "tree_id": "t2",
            "changed": [".autosaddler/session_output.json", "a.txt", ".autosaddler/INSTRUCTIONS.md", ".git/config"],
            "deleted": ["old.txt", ".agents/skills/s/SKILL.md"],
        },
        {"data": base64.b64encode(b'{"ok": 1}').decode("ascii")},
        {"data": base64.b64encode(b"x").decode("ascii")},
    )

    outcome = autosaddler_runner.ProposeTransport(channel, tmp_path, None).propose(
        workspace, f"Improve {workspace}/a.txt.", output
    )

    assert outcome["text"] == '{"ok": 1}'
    assert outcome["usage"][0]["status"] == "success"
    # The engine loop meters the harness step, so the session reports no cost of its own.
    assert outcome["usage"][0]["provider_cost"] is None
    put, propose, *reads = _requests(writer)
    assert sorted(put["files"]) == [
        ".agents/skills/s/SKILL.md",
        ".autosaddler/INSTRUCTIONS.md",
        ".autosaddler/session_context.json",
        "old.txt",
    ]
    assert put["base_tree_id"] is None
    assert propose == {"op": "propose", "task": "Work in ..\n\nImprove ./a.txt.", "tree_id": "t1"}
    assert [read["path"] for read in reads] == [".autosaddler/session_output.json", "a.txt"]
    assert all(read["tree_id"] == "t2" for read in reads)
    assert (workspace / "a.txt").read_text() == "x"
    assert not (workspace / "old.txt").exists()
    assert (workspace / ".autosaddler" / "INSTRUCTIONS.md").read_text() == f"Work in {workspace}."
    assert (workspace / ".agents" / "skills" / "s" / "SKILL.md").read_text() == "skill"


@pytest.mark.parametrize(
    ("replies", "message"),
    [
        ([{"error": "bad path"}], "refused the session workspace"),
        ([{"tree_id": "t1"}, {"error": "BoxFailureError"}], "harness step failed: BoxFailureError"),
        ([{"tree_id": "t1"}, {"tree_id": "t2", "changed": [], "deleted": []}], "wrote no session output"),
    ],
    ids=["refused-tree", "failed-step", "no-output"],
)
def test_a_session_whose_harness_step_fails_or_writes_no_output_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replies: list[dict[str, Any]], message: str
) -> None:
    """A refused tree, a failed step or a missing output file ends the session as failed, with no cost.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream outcome types.
        replies: The worker's replies.
        message: A part of the failure text.
    """
    _plain_outcomes(monkeypatch)
    workspace = _session(tmp_path)
    channel, _ = _channel(*replies)

    outcome = autosaddler_runner.ProposeTransport(channel, tmp_path, None).propose(
        workspace, "go", workspace / ".autosaddler" / "session_output.json"
    )

    assert message in outcome["text"]
    assert outcome["usage"][0]["status"] == "failed"
    assert outcome["usage"][0]["provider_cost"] is None


@pytest.mark.parametrize("path", [".GIT/config", ".GIT", "a/.Git/HEAD"])
def test_a_git_path_in_any_case_is_refused(tmp_path: Path, path: str) -> None:
    """A case-insensitive disk opens ``.GIT`` as ``.git``, so an agent's path can not reach it in any case.

    Args:
        tmp_path: The session workspace.
        path: The agent's path.
    """
    with pytest.raises(ValueError):
        autosaddler_runner._inside(tmp_path, path)


@pytest.mark.parametrize("path", ["../out.txt", "a/../../b"])
def test_an_agent_path_outside_the_workspace_is_refused(tmp_path: Path, path: str) -> None:
    """A changed path that leaves the workspace never comes back into it.

    Args:
        tmp_path: The session workspace.
        path: The agent's path.
    """
    with pytest.raises(ValueError):
        autosaddler_runner._inside(tmp_path, path)


def test_a_text_session_tree_leaves_out_git_paths_in_any_case(tmp_path: Path) -> None:
    """The session tree leaves out a ``.Git`` folder.

    Args:
        tmp_path: The process folder.
    """
    workspace = tmp_path / "session"
    (workspace / "sub" / ".Git").mkdir(parents=True)
    (workspace / "sub" / ".Git" / "config").write_text("x")
    (workspace / "a.txt").write_text("a")
    channel, _ = _channel()

    assert autosaddler_runner.ProposeTransport(channel, tmp_path, None).workspace_files(workspace) == {"a.txt": b"a"}


def _seed_replies(files: dict[str, str]) -> list[dict[str, Any]]:
    """Give the worker's replies to one listing of the seed tree and a read of each file the session copy holds.

    Args:
        files: The seed tree's file text by path.

    Returns:
        The replies, in the order the transport asks.
    """
    reads = [
        {"data": base64.b64encode(files[path].encode()).decode("ascii")}
        for path in sorted(files)
        if ".git" not in PurePosixPath(path).parts
        and PurePosixPath(path).parts[0] not in autosaddler_runner._SESSION_SKIPPED_ROOT
    ]
    return [{"paths": sorted(files)}, *reads]


def _upstream_workspace(tmp_path: Path, files: dict[str, str]) -> Path:
    """Build a session workspace as upstream copies it from the parent version: with no ``.git``.

    Args:
        tmp_path: The process folder.
        files: The parent version's file text by path.

    Returns:
        The session workspace.
    """
    workspace = tmp_path / "session"
    for path, text in files.items():
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_text(text)
    return workspace


def test_a_repository_session_tree_sends_only_the_files_that_differ_from_the_seed(tmp_path: Path) -> None:
    """The tree starts from the seed tree, so only the files that differ from the seed's go up.

    Args:
        tmp_path: The process folder.
    """
    workspace = _upstream_workspace(tmp_path, {"same.txt": "same", "edit.txt": "new", "new.txt": "added"})
    (workspace / ".autosaddler").mkdir()
    (workspace / ".autosaddler" / "INSTRUCTIONS.md").write_text("go")
    channel, writer = _channel(*_seed_replies({"same.txt": "same", "edit.txt": "old", ".git/config": "x"}))

    files = autosaddler_runner.ProposeTransport(channel, tmp_path, "seed").workspace_files(workspace)

    assert files == {".autosaddler/INSTRUCTIONS.md": b"go", "edit.txt": b"new", "new.txt": b"added"}
    # The seed's .git is never read.
    assert _requests(writer) == [
        {"op": "list_files", "path": "", "tree_id": "seed"},
        {"op": "read_file", "path": "edit.txt", "tree_id": "seed"},
        {"op": "read_file", "path": "same.txt", "tree_id": "seed"},
    ]


def test_a_repository_session_removes_the_seed_files_the_parent_version_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A seed file that the parent version deleted or moved is removed from the session tree by one command.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream outcome types.
    """
    _plain_outcomes(monkeypatch)
    workspace = _upstream_workspace(tmp_path, {"keep.txt": "keep", "moved.txt": "moved"})
    seed = {"keep.txt": "keep", "gone.txt": "gone", "old name.txt": "moved", "sub/x.txt": "x"}
    channel, writer = _channel(
        *_seed_replies(seed),
        {"tree_id": "t1"},
        {"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False, "tree_id": "t2"},
        {"error": "stop"},
    )

    autosaddler_runner.ProposeTransport(channel, tmp_path, "seed").propose(workspace, "go", workspace / "out")

    put, command, propose = (r for r in _requests(writer) if r["op"] != "read_file" and r["op"] != "list_files")
    assert sorted(put["files"]) == ["moved.txt"]
    assert put["base_tree_id"] == "seed"
    assert command == {"op": "command", "tree_id": "t1", "command": "rm -f -- gone.txt 'old name.txt' sub/x.txt"}
    assert propose["tree_id"] == "t2"


def test_a_repository_session_with_no_deletion_runs_no_command_and_reads_the_seed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With nothing deleted the harness step gets the written tree directly, and a second session reads no seed.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream outcome types.
    """
    _plain_outcomes(monkeypatch)
    workspace = _upstream_workspace(tmp_path, {"a.txt": "a"})
    channel, writer = _channel(*_seed_replies({"a.txt": "a"}), {"tree_id": "t1"}, {"error": "stop"}, {"tree_id": "t3"})
    transport = autosaddler_runner.ProposeTransport(channel, tmp_path, "seed")

    transport.propose(workspace, "go", workspace / "out")
    transport.workspace_files(workspace)

    assert [request["op"] for request in _requests(writer)] == ["list_files", "read_file", "put_files", "propose"]


def test_a_repository_session_keeps_the_seed_files_that_upstream_leaves_out_of_the_session_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seed's .github, AGENTS.md and CLAUDE.md are never deleted, sent or brought back, so the candidate keeps them.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream outcome types.
    """
    _plain_outcomes(monkeypatch)
    seed = {".github/workflows/x.yml": "on: push", "AGENTS.md": "rules", "CLAUDE.md": "rules", "a.txt": "a"}
    # Upstream's session copy has no .github, AGENTS.md or CLAUDE.md.
    workspace = _upstream_workspace(tmp_path, {"a.txt": "a"})
    output = workspace / ".autosaddler" / "session_output.json"
    agent_changes = [".autosaddler/session_output.json", "a.txt", "AGENTS.md", ".github/workflows/x.yml"]
    channel, writer = _channel(
        *_seed_replies(seed),
        {"tree_id": "t1"},
        {"tree_id": "t2", "changed": agent_changes, "deleted": ["CLAUDE.md"]},
        {"data": base64.b64encode(b"{}").decode("ascii")},
        {"data": base64.b64encode(b"edited").decode("ascii")},
    )
    transport = autosaddler_runner.ProposeTransport(channel, tmp_path, "seed")

    outcome = transport.propose(workspace, "go", output)
    (workspace / "a.txt").write_text("next")
    files = transport.workspace_files(workspace)

    assert outcome["usage"][0]["status"] == "success"
    requests = _requests(writer)
    # The seed tree is the base and no command runs, so the session tree keeps all three files unchanged.
    assert [request["op"] for request in requests] == [
        "list_files",
        "read_file",
        "put_files",
        "propose",
        "read_file",
        "read_file",
    ]
    assert requests[1]["path"] == "a.txt"
    assert requests[2]["files"] == {}
    assert requests[2]["base_tree_id"] == "seed"
    assert [request["path"] for request in requests[4:]] == [".autosaddler/session_output.json", "a.txt"]
    assert sorted(path.relative_to(workspace).as_posix() for path in workspace.rglob("*") if path.is_file()) == [
        ".autosaddler/session_output.json",
        "a.txt",
    ]
    assert files == {".autosaddler/session_output.json": b"{}", "a.txt": b"next"}
    assert transport.deleted_paths(workspace) == []


_UPSTREAM_SESSION_COPY = """
import tempfile
from pathlib import Path

import autosaddler_runner as runner
from autosaddler.v2.core.engine import _prepare_session_attempt_workspace

names = {".git", *runner._SESSION_SKIPPED_ROOT, "kept.txt", ".agents"}
with tempfile.TemporaryDirectory() as folder:
    source, destination = Path(folder, "source"), Path(folder, "destination")
    source.mkdir()
    for name in names:
        (source / name).write_text("x")
    _prepare_session_attempt_workspace(source, destination)
    print(sorted(names - {path.name for path in destination.iterdir()}))
"""


def test_the_skipped_root_paths_match_the_upstream_session_copy(tmp_path: Path) -> None:
    """The runner's copy of the root paths that upstream leaves out of a session matches upstream's rule.

    Args:
        tmp_path: Folder with the runner files and the probe script.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    for name, text in _runner_files().items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "probe.py").write_text(_UPSTREAM_SESSION_COPY)

    run = subprocess.run([python, "probe.py"], cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False)

    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == repr(sorted({".git", *autosaddler_runner._SESSION_SKIPPED_ROOT}))


def test_a_folder_that_becomes_a_file_comes_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The deletes remove the folder they empty, so a file of the same name can take its place.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream outcome types.
    """
    _plain_outcomes(monkeypatch)
    workspace = _upstream_workspace(tmp_path, {"a/b/x.txt": "x", "keep/y.txt": "y"})
    (workspace / "empty").mkdir()
    channel, _ = _channel(
        {"tree_id": "t1"},
        {"tree_id": "t2", "changed": [".autosaddler/session_output.json", "a", "empty"], "deleted": ["a/b/x.txt"]},
        {"data": base64.b64encode(b"{}").decode("ascii")},
        {"data": base64.b64encode(b"file").decode("ascii")},
        {"data": base64.b64encode(b"was a folder").decode("ascii")},
    )

    outcome = autosaddler_runner.ProposeTransport(channel, tmp_path, None).propose(
        workspace, "go", workspace / ".autosaddler" / "session_output.json"
    )

    assert outcome["usage"][0]["status"] == "success"
    assert (workspace / "a").read_text() == "file"
    assert (workspace / "empty").read_text() == "was a folder"
    assert (workspace / "keep" / "y.txt").read_text() == "y"


def test_reflect_is_one_model_call_with_the_session_files_and_no_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reflect writes only lessons, so it is one model call whose prompt holds the session files.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream outcome types.
    """
    _plain_outcomes(monkeypatch)
    workspace = _session(tmp_path)
    channel, writer = _channel({"text": '```json\n{"lessons": []}\n```', "cost_cents": "3"})

    outcome = autosaddler_runner.ReflectTransport(channel, tmp_path).ask(workspace, f"Reflect in {workspace}.")

    assert outcome["text"] == '{"lessons": []}'
    assert outcome["usage"][0]["status"] == "success"
    assert outcome["usage"][0]["provider_cost"] == pytest.approx(0.03)
    assert outcome["usage"][0]["provider_cost_unit"] == "usd"
    (request,) = _requests(writer)
    assert sorted(request) == ["op", "prompt"]
    system, user = request["prompt"]
    assert system == {"role": "system", "content": "Work in /work/session."}
    assert user["content"].startswith("Reflect in /work/session.\n\n" + autosaddler_runner._REFLECT_NOTE)
    assert "## .autosaddler/session_context.json\n\n{}" in user["content"]
    assert "## .agents/skills/s/SKILL.md\n\nskill" in user["content"]
    assert "INSTRUCTIONS.md" not in user["content"]


def test_a_failed_reflect_call_keeps_its_committed_cost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A billed model failure fails the session and still reports its cost.

    Args:
        tmp_path: The process folder.
        monkeypatch: Replaces the upstream outcome types.
    """
    _plain_outcomes(monkeypatch)
    channel, _ = _channel({"error": "ModelCallFailedError: ConnectionError", "cost_cents": "3"})

    outcome = autosaddler_runner.ReflectTransport(channel, tmp_path).ask(tmp_path, "go")

    assert "ConnectionError" in outcome["text"]
    assert outcome["usage"][0]["status"] == "failed"
    assert outcome["usage"][0]["provider_cost"] == pytest.approx(0.03)


def test_the_session_files_text_stops_at_its_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The files go in path order, and the limit cut says where it stopped.

    Args:
        tmp_path: The process folder.
        monkeypatch: Lowers the size limit.
    """
    monkeypatch.setattr(autosaddler_runner, "_REFLECT_FILE_CHARS", 6)
    (tmp_path / ".autosaddler").mkdir()
    (tmp_path / ".autosaddler" / "a.json").write_text("1234")
    (tmp_path / ".autosaddler" / "b.json").write_text("5678")
    (tmp_path / ".autosaddler" / "c.json").write_text("9")

    text = autosaddler_runner.session_files_text(tmp_path)

    assert text == (
        "## .autosaddler/a.json\n\n1234\n\n## .autosaddler/b.json\n\n56\n"
        "[The limit cut this file and every file after it.]"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [('```json\n{"a": 1}\n```', '{"a": 1}'), ('```\n{"a": 1}\n```', '{"a": 1}'), (' {"a": 1}\n', '{"a": 1}')],
)
def test_a_json_answer_loses_its_code_fence(text: str, expected: str) -> None:
    """Upstream parses the answer as JSON, so a Markdown fence around it goes.

    Args:
        text: The model's answer.
        expected: The JSON text.
    """
    assert autosaddler_runner.json_answer(text) == expected


@pytest.mark.parametrize(
    ("kind", "repository", "provider"),
    [
        ("reflect", False, "reflect"),
        ("reflect", True, "reflect"),
        ("evolve", False, "propose"),
        ("evolve", True, "reflect"),
        ("diagnose_patch", False, "propose"),
        ("diagnose_patch", True, "propose"),
    ],
)
def test_the_router_sends_each_session_that_writes_no_candidate_to_the_model_call(
    kind: str, repository: bool, provider: str
) -> None:
    """Diagnose_patch writes the candidate, so it is a harness step; reflect and a repository evolve are model calls.

    Args:
        kind: The session kind.
        repository: Whether the run is a repository run.
        provider: The provider that must get the session.
    """

    class _Provider:
        """Name itself as the session's result."""

        def __init__(self, name: str) -> None:
            """Hold the name.

            Args:
                name: The provider's name.
            """
            self.name = name

        async def run(self, request: Any) -> str:
            """Answer with the name.

            Args:
                request: Not used.

            Returns:
                The name.
            """
            return self.name

    router = autosaddler_runner.SessionRouter(_Provider("propose"), _Provider("reflect"), repository)
    request = SimpleNamespace(spec=SimpleNamespace(kind=kind))

    assert asyncio.run(router.run(request)) == provider


def test_the_seed_tree_becomes_a_git_checkout(tmp_path: Path) -> None:
    """One listing call and one read per file rebuild the seed tree, with no box command.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    channel, writer = _channel({"paths": ["run.sh", "src/a.py"]}, {"data": "ZWNobyBoaQo="}, {"data": "cHJpbnQoMSkK"})

    base = autosaddler_runner.checkout_seed(channel, "seed", tmp_path / "checkout")

    checkout = tmp_path / "checkout"
    assert (checkout / "src" / "a.py").read_text() == "print(1)\n"
    assert (checkout / "run.sh").read_text() == "echo hi\n"
    assert autosaddler_runner._git_output(checkout, "rev-parse", "HEAD").strip() == base
    assert autosaddler_runner._git_output(checkout, "status", "--porcelain") == ""
    assert _requests(writer) == [
        {"op": "list_files", "tree_id": "seed", "path": ""},
        {"op": "read_file", "tree_id": "seed", "path": "run.sh"},
        {"op": "read_file", "tree_id": "seed", "path": "src/a.py"},
    ]


def test_a_seed_tree_leaves_out_its_git_folder(tmp_path: Path) -> None:
    """Seeded Git config and hooks are not read or written, so the checkout's own ``git`` calls run none of them.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    marker = tmp_path / "ran"
    files = {
        ".git/config": f"[core]\n\tfsmonitor = touch {marker}\n".encode(),
        ".git/hooks/post-commit": f"#!/bin/sh\ntouch {marker}\n".encode(),
        "src/.GIT/config": b"[core]\n",
        "a.txt": b"a\n",
    }
    read: list[str] = []

    def read_file(tree_id: str, path: str) -> bytes:
        """Serve one seed file, and note which one was read.

        Args:
            tree_id: The seed tree.
            path: The file path.

        Returns:
            The file bytes.
        """
        read.append(path)
        return files[path]

    channel = SimpleNamespace(list_files=lambda tree_id, path: list(files), read_file=read_file)

    base = autosaddler_runner.checkout_seed(channel, "seed", tmp_path / "checkout")

    checkout = tmp_path / "checkout"
    assert read == ["a.txt"]
    assert (checkout / "a.txt").read_text() == "a\n"
    assert not (checkout / "src").exists()
    assert (checkout / ".git" / "config").read_bytes() != files[".git/config"]
    assert not (checkout / ".git" / "hooks" / "post-commit").exists()
    assert not marker.exists()
    assert autosaddler_runner._git_output(checkout, "rev-parse", "HEAD").strip() == base


def test_a_seed_tree_the_worker_can_not_list_stops_the_run(tmp_path: Path) -> None:
    """When the seed tree is no folder the worker can list, the run has no versions to start from.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    channel, _ = _channel({"paths": None})

    with pytest.raises(RuntimeError, match="Could not list the seed tree"):
        autosaddler_runner.checkout_seed(channel, "seed", tmp_path / "checkout")


def test_worker_events_go_out_as_progress_and_log_requests() -> None:
    """The evaluator's box prefixes become the worker's ``progress`` and ``log`` requests."""
    channel, writer = _channel({}, {})

    channel.emit(autosaddler_runner._PROGRESS_PREFIX, {"event": "case_scored", "score": math.inf})
    channel.emit(autosaddler_runner._LOG_PREFIX, {"event": "rule.block"})

    assert _requests(writer) == [
        {"op": "progress", "event": {"event": "case_scored", "score": None}},
        {"op": "log", "record": {"event": "rule.block"}},
    ]


@pytest.mark.parametrize(
    ("cases", "expected"),
    [(None, [None]), ([], [None]), ([{"q": 1}], [{"q": 1}]), ([{"q": 1}, {"q": 2}], [{"q": 1}, {"q": 2}])],
)
def test_visible_examples_need_no_cases(cases: list[Any] | None, expected: list[Any]) -> None:
    """Zero cases score the candidate once; one or many are diagnosed and confirmed on the same examples.

    Args:
        cases: The run's cases, if any.
        expected: The examples both upstream splits score.
    """
    assert autosaddler_runner.visible_examples(cases) == expected


def test_a_blank_seed_is_a_valid_starting_component() -> None:
    """A run without a starting point starts AutoSaddler from an empty text instead of crashing."""
    assert autosaddler_runner.baseline_components("") == {autosaddler_runner._SINGLE_COMPONENT: ""}
    with pytest.raises(ValueError, match="seed candidate"):
        autosaddler_runner.baseline_components(None)


def _verify_readme_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on_block: Any) -> tuple[bool, str, str]:
    """Run the repository verifier on a checkout whose agent changed ``README.md``.

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Replaces upstream's verdict type, absent from this interpreter.
        on_block: The verifier's block callback, or ``None``.

    Returns:
        The verdict's acceptance, check name and reason.
    """
    monkeypatch.setattr(autosaddler_runner, "GitVerificationVerdict", lambda *fields: fields)
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src" / "app.py").write_text("x = 1\n")
    (source / "README.md").write_text("hi\n")
    archive = tmp_path / "tree.tgz"
    subprocess.run(["tar", "-czf", str(archive), "-C", str(source), "."], check=True)
    chunks = []
    for index, chunk in enumerate(repo_tree.archive_chunks(archive)):
        chunks.append(tmp_path / f"tree.{index}.b64")
        chunks[-1].write_text(chunk)
    checkout = repo_tree.unpack_tree(chunks, tmp_path / "checkout")
    base = subprocess.run(
        ["git", "rev-parse", repo_tree.BASE_REF], cwd=checkout, check=True, capture_output=True, text=True
    ).stdout.strip()
    (checkout / "README.md").write_text("changed\n")
    verify = autosaddler_runner.repo_verifier(base, ["src"], [], on_block=on_block)
    accepted, check, reason, _ = verify(SimpleNamespace(workspace=checkout, changed_paths=["README.md"]))
    return accepted, check, reason


def test_a_constrained_repository_block_gives_the_illegal_action_message_and_a_run_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under a constraints file, a path block reads the fixed message and reaches the run log as ``rule.block``.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces upstream's verdict type.
    """
    channel, writer = _channel({})
    accepted, check, reason = _verify_readme_edit(tmp_path, monkeypatch, autosaddler_runner.rule_blocker(channel))
    assert (accepted, check, reason) == (False, "repository-rules", repo_tree.ILLEGAL_ACTION_MESSAGE)
    requests = _requests(writer)
    assert [request["op"] for request in requests] == ["log"]
    record = requests[0]["record"]
    assert record["event"] == repo_tree.RULE_BLOCK_EVENT
    assert record["source"] == "engine"
    assert record["fields"]["rule"] == repo_tree.PATH_RULE
    assert "README.md" in record["fields"]["reason"]


def test_a_constrained_repository_block_in_a_box_prints_a_run_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Under a constraints file, a path block reads the fixed message and reaches the run log as ``rule.block``.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces upstream's verdict type.
        capsys: Captures the run event line.
    """
    blocker = autosaddler_runner.rule_blocker(autosaddler_runner.EvaluatorMailbox("testnonce", 1.0))
    accepted, check, reason = _verify_readme_edit(tmp_path, monkeypatch, blocker)
    assert (accepted, check, reason) == (False, "repository-rules", repo_tree.ILLEGAL_ACTION_MESSAGE)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("APP_NATIVE_LOG testnonce ")]
    assert len(lines) == 1
    record = json.loads(lines[0].split(" ", 2)[2])
    assert record["event"] == repo_tree.RULE_BLOCK_EVENT
    assert record["source"] == "engine"
    assert record["fields"]["rule"] == repo_tree.PATH_RULE
    assert "README.md" in record["fields"]["reason"]


def test_an_unconstrained_repository_block_keeps_naming_the_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a constraints file, the verifier names the refused path and logs no rule event.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces upstream's verdict type.
    """
    accepted, check, reason = _verify_readme_edit(tmp_path, monkeypatch, None)
    assert (accepted, check) == (False, "repository-rules")
    assert "README.md" in reason


def test_a_development_aggregate_with_a_crashed_case_never_stops_or_leads() -> None:
    """A mean with a crashed case is not best, shows no score and does not stop the run (SKY-367, SKY-751)."""
    emitted: list[Any] = []
    evaluator = SimpleNamespace(
        best_development=None,
        no_score_candidates=set(),
        run_failed_candidates=set(),
        stop_at_score=0.5,
        versions={"c1": 1, "c2": 2},
        case_ids={"a": "0", "b": "1"},
        mailbox=SimpleNamespace(total_evals=2, emit=lambda *args: emitted.append(args)),
    )
    floor = autosaddler_runner._NO_SCORE_FLOOR
    crashed = [
        SimpleNamespace(case_id="a", score=0.9, metadata={}),
        SimpleNamespace(case_id="b", score=floor, metadata={"scorer_feedback": {"status": "run_failed"}}),
    ]

    autosaddler_runner.AppEvaluator._report_development(evaluator, "c1", "text one", (0.9 + floor) / 2, crashed)

    assert evaluator.best_development is None
    assert emitted == []
    assert evaluator.no_score_candidates == evaluator.run_failed_candidates == {"c1"}
    metric_error = [SimpleNamespace(**{**vars(item), "metadata": {}}) for item in crashed]
    autosaddler_runner.AppEvaluator._report_development(evaluator, "c3", "text three", None, metric_error)
    assert evaluator.no_score_candidates == {"c1", "c3"}
    assert evaluator.run_failed_candidates == {"c1"}
    scored = [SimpleNamespace(case_id="a", score=0.9), SimpleNamespace(case_id="b", score=0.7)]
    with pytest.raises(autosaddler_runner.TargetReached):
        autosaddler_runner.AppEvaluator._report_development(evaluator, "c2", "text two", 0.8, scored)
    assert evaluator.best_development["best_candidate"] == "text two"


@pytest.mark.parametrize(("cost_usd", "cost", "unit"), [(0.25, 0.25, "usd"), (0.0, None, None)])
def test_a_harness_session_cost_carries_its_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cost_usd: float, cost: float | None, unit: str | None
) -> None:
    """Upstream refuses a cost with no unit, so a harness session's dollar cost goes out as ``usd``.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces the upstream outcome types, the harness session and ``HOME``.
        cost_usd: The harness session's dollar cost.
        cost: The provider cost the session must report.
        unit: The cost unit the session must report.
    """
    _plain_outcomes(monkeypatch)
    outcome = autosaddler_runner.harness_bridge.SessionOutcome(
        text="done",
        stdout="",
        stderr="",
        returncode=0,
        usage={"input_tokens": 5, "output_tokens": 3},
        cost_usd=cost_usd,
        duration_seconds=1.0,
    )
    monkeypatch.setattr(autosaddler_runner.harness_bridge, "run_session", lambda *args, **kwargs: outcome)
    monkeypatch.setenv("HOME", str(tmp_path))
    transport = autosaddler_runner.HarnessTransport({}, "m1")
    session = SimpleNamespace(workspace=tmp_path, task_prompt="go", session_id="s1")

    (usage,) = asyncio.run(transport.run(session, 1.0))["usage"]

    assert (usage["provider_cost"], usage["provider_cost_unit"]) == (cost, unit)


def test_harness_sessions_send_each_refusal_to_the_run_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pass each hidden-path refusal of a harness session to the run log as ``proposer.refusal``.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Replaces the harness session and ``HOME``.
        capsys: Captures the run log line.
    """
    outcome = autosaddler_runner.harness_bridge.SessionOutcome(
        text=None,
        stdout="",
        stderr="",
        returncode=0,
        usage={},
        cost_usd=0.0,
        duration_seconds=1.0,
        timed_out=True,
        refusals=[{"tool": "read", "kind": "scoring"}],
    )
    monkeypatch.setattr(autosaddler_runner.harness_bridge, "run_session", lambda *args, **kwargs: outcome)
    monkeypatch.setenv("HOME", str(tmp_path))
    logger = autosaddler_runner.refusal_logger(autosaddler_runner.EvaluatorMailbox("testnonce", 1.0))
    transport = autosaddler_runner.HarnessTransport({}, "m1", logger)
    session = SimpleNamespace(workspace=tmp_path, task_prompt="go", session_id="s1")

    with pytest.raises(TimeoutError):
        asyncio.run(transport.run(session, 1.0))

    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("APP_NATIVE_LOG testnonce ")]
    assert len(lines) == 1
    record = json.loads(lines[0].split(" ", 2)[2])
    assert record["event"] == "proposer.refusal"
    assert record["fields"] == {"tool": "read", "kind": "scoring"}


# The setup marks its own output; the fake proposer logs whether that output
# is in the folder it runs in, and prints a reply.
_SESSION_SETUP = """
import os, pathlib, sys
pathlib.Path("setup-out").mkdir()
pathlib.Path("setup-out/ready").write_text("ok")
with open(sys.argv[1], "a") as log:
    log.write(f"setup {os.getcwd()}\\n")
"""
_SESSION_AGENT = """
import os, pathlib, sys
with open(sys.argv[1], "a") as log:
    log.write(f"agent {os.getcwd()} {pathlib.Path('setup-out/ready').exists()}\\n")
print("done")
"""


def test_each_autosaddler_session_worktree_gets_the_files_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upstream gives each session a new worktree; the setup runs once, and each worktree gets its output (SKY-753).

    Args:
        tmp_path: Guest folder.
        monkeypatch: Working folder, home folder and the upstream classes the guest builds.
    """
    tree = io.BytesIO()
    with tarfile.open(fileobj=tree, mode="w:gz") as packed:
        info = tarfile.TarInfo("src.txt")
        info.size = 1
        packed.addfile(info, io.BytesIO(b"v"))
    chunk = tmp_path / "chunk-0"
    chunk.write_text(base64.b64encode(tree.getvalue()).decode("ascii"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv(harness_bridge.KEY_ENV, "k")
    monkeypatch.setattr(autosaddler_runner, "GitHarnessSpace", SimpleNamespace)
    monkeypatch.setattr(autosaddler_runner, "SessionUsage", SimpleNamespace)
    monkeypatch.setattr(autosaddler_runner, "TransportOutcome", SimpleNamespace)
    log = tmp_path / "proposer.log"
    proposer = {
        "run_command": shlex.join([sys.executable, "-c", _SESSION_AGENT, str(log)]),
        "output_format": "plain",
        "files": {},
        "env": {},
        "file_command": True,
        "setup": [sys.executable, "-c", _SESSION_SETUP, str(log)],
    }
    repo = {"chunks": [str(chunk)], "editable_paths": ["."], "readonly_paths": []}
    mailbox = autosaddler_runner.EvaluatorMailbox("testnonce", 1.0)

    space, _base = autosaddler_runner.repo_space(repo, "", tmp_path / "run", proposer, mailbox)
    transport = autosaddler_runner.HarnessTransport(proposer, "m1")
    worktrees = [tmp_path / "run" / "worktrees" / name for name in ("w1", "w2")]
    for index, worktree in enumerate(worktrees):
        subprocess.run(
            ["git", "worktree", "add", "--quiet", "--detach", str(worktree), space.base_revision],
            cwd=space.source_repo,
            check=True,
        )
        session = SimpleNamespace(workspace=worktree, task_prompt="Improve it.", session_id=f"s{index}")
        asyncio.run(transport.run(session, 30.0))

    assert log.read_text().splitlines() == [
        f"setup {worktrees[0]}",
        f"agent {worktrees[0]} True",
        f"agent {worktrees[1]} True",
    ]
    assert not (space.source_repo / "setup-out").exists()
    for worktree in worktrees:
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=worktree,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert status == ""


def test_the_runs_stop_kills_a_setup_that_an_in_process_session_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AutoSaddler runs sessions in its own process, without the bridge's SIGTERM handler; its stop ends the setup.

    Args:
        tmp_path: The checkout and the setup's pid file.
        monkeypatch: Home folder and the proposer key.
    """
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "a.txt").write_text("tracked")
    for arguments in (["init", "--quiet"], ["add", "--all"], ["commit", "--quiet", "--no-verify", "-m", "base"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments], cwd=checkout, check=True
        )
    pid_file = tmp_path / "setup.pid"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv(harness_bridge.KEY_ENV, "k")
    proposer = {
        "run_command": "echo done",
        "output_format": "plain",
        "files": {},
        "env": {},
        "setup": [
            sys.executable,
            "-c",
            f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)",
        ],
    }
    transport = autosaddler_runner.HarnessTransport(proposer, "m1")
    session = SimpleNamespace(workspace=checkout, task_prompt="x", session_id="s0")
    errors: list[BaseException] = []

    def drive() -> None:
        """Run the session and keep the error it ends with."""
        try:
            asyncio.run(transport.run(session, 120.0))
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=drive, daemon=True)
    worker.start()
    deadline = time.monotonic() + 20
    while not pid_file.exists() or not pid_file.read_text():
        assert time.monotonic() < deadline, "the setup did not start"
        time.sleep(0.05)
    setup_pid = int(pid_file.read_text())
    try:
        autosaddler_runner._stop_children()
        worker.join(timeout=20)

        assert not worker.is_alive()
        assert len(errors) == 1
        assert "[proposer] setup command in ascent.toml" in str(errors[0])
        with pytest.raises(ProcessLookupError):
            os.kill(setup_pid, 0)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(setup_pid, signal.SIGKILL)


def _evaluation(
    scores: dict[str, float | None], failed: frozenset[str] = frozenset(), split: str = "train"
) -> SimpleNamespace:
    """Build an upstream-shaped evaluation with one observation per case.

    Args:
        scores: Each case's score; ``None`` is an invalid observation, as upstream records a non-finite score.
        failed: Cases whose scorer feedback has the run-failed status.
        split: Upstream split of the evaluation.

    Returns:
        An evaluation with upstream's fields and aggregate over the valid cases.
    """
    observations = [
        SimpleNamespace(
            case_id=case_id,
            repetition=0,
            score=score,
            is_valid=score is not None,
            metadata={
                "scorer_feedback": {"feedback": "Run failed: boom", "status": "run_failed"}
                if case_id in failed
                else {"feedback": "ok"}
            },
        )
        for case_id, score in scores.items()
    ]
    valid = [score for score in scores.values() if score is not None]
    return SimpleNamespace(
        aggregate_score=sum(valid) / len(valid) if valid else None,
        requested_case_ids=tuple(scores),
        observations=observations,
        split=split,
    )


def _three(aggregate: float, crashed: bool, split: str = "train") -> SimpleNamespace:
    """Build an evaluation over cases ``a``, ``b`` and ``c``, where ``c`` may have a failed [run] entry.

    Args:
        aggregate: Score of every valid case, so also upstream's mean.
        crashed: Whether case ``c`` had a failed [run] entry.
        split: Upstream split of the evaluation.

    Returns:
        The evaluation.
    """
    if crashed:
        return _evaluation({"a": aggregate, "b": aggregate, "c": None}, frozenset({"c"}), split)
    return _evaluation({"a": aggregate, "b": aggregate, "c": aggregate}, split=split)


class _MeanRanking:
    """Rank like upstream: the highest mean over the valid cases wins, and no mean is an error."""

    def select(self, candidates: list[tuple[Any, Any]]) -> tuple[Any, Any]:
        """Select the pair with the highest aggregate.

        Args:
            candidates: ``(candidate, evaluation)`` pairs.

        Returns:
            The selected pair.

        Raises:
            ValueError: A pair has no aggregate, as upstream raises.
        """
        if any(evaluation.aggregate_score is None for _, evaluation in candidates):
            raise ValueError("Ranking requires valid development aggregates")
        return max(candidates, key=lambda item: item[1].aggregate_score)


class _StrictImprovement:
    """Accept like upstream: a higher mean over the matched valid cases wins, and no matched case is an error."""

    def compare(self, parent: Any, child: Any) -> SimpleNamespace:
        """Accept the child when its mean over the matched valid cases is higher.

        Args:
            parent: Parent evaluation.
            child: Child evaluation.

        Returns:
            A verdict with ``accepted``.

        Raises:
            ValueError: No case is valid on both sides, as upstream raises.
        """
        pairs = [
            (before.score, after.score)
            for before, after in zip(parent.observations, child.observations, strict=True)
            if before.is_valid and after.is_valid
        ]
        if not pairs:
            raise ValueError("Acceptance has no matched valid observations")
        return SimpleNamespace(accepted=sum(after for _, after in pairs) > sum(before for before, _ in pairs))


def _acceptance(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Build the wrapped acceptance with upstream's verdict type stood in.

    Args:
        monkeypatch: Stands in for upstream's domain module, which needs Python 3.12.

    Returns:
        The acceptance policy the runner uses.
    """
    monkeypatch.setattr(autosaddler_runner, "as_domain", SimpleNamespace(PatchVerdict=SimpleNamespace))
    return autosaddler_runner.NoScoreRejectedAcceptance(_StrictImprovement())


def test_ranking_never_selects_a_version_with_a_failed_run_case() -> None:
    """A version that crashed on one case and scored high elsewhere loses to a lower, fully scored one (SKY-751)."""
    ranking = autosaddler_runner.NoScoreLastRanking(_MeanRanking())

    assert ranking.select([("crashed", _three(0.9, True)), ("scored", _three(0.3, False))])[0] == "scored"
    assert ranking.select([("crashed", _three(0.9, True)), ("low", _three(0.1, True))])[0] == "crashed"


def test_ranking_returns_the_seed_when_no_version_has_a_score() -> None:
    """With no version free of a failed ``[run]`` case, ranking returns the seed, reported with no score (SKY-751)."""
    ranking = autosaddler_runner.NoScoreLastRanking(_MeanRanking())
    nothing = _evaluation({"a": None}, frozenset({"a"}), "development")
    partial = _evaluation({"a": 0.4, "b": None}, frozenset({"b"}), "development")
    metric_error = _evaluation({"a": 0.9, "b": None}, split="development")

    assert ranking.select([("seed", nothing), ("child", partial)])[0] == "seed"
    assert ranking.select([("seed", nothing), ("child", nothing)])[0] == "seed"
    assert ranking.select([("seed", metric_error), ("child", partial)])[0] == "seed"
    assert ranking.select([("child", partial), ("other", nothing)])[0] == "child"


def test_ranking_still_ranks_versions_with_a_metric_error_by_score() -> None:
    """A metric error on one case for every version keeps the fill, so the best mean still wins (SKY-751, SKY-367)."""
    ranking = autosaddler_runner.NoScoreLastRanking(_MeanRanking())
    seed = _evaluation({"a": 0.2, "b": None}, split="development")
    better = _evaluation({"a": 0.9, "b": None}, split="development")
    worse = _evaluation({"a": 0.1, "b": None}, split="development")

    assert ranking.select([("seed", seed), ("better", better), ("worse", worse)])[0] == "better"
    assert ranking.select([("seed", seed), ("worse", worse)])[0] == "seed"


def test_training_evidence_never_shows_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent's evidence shows no score for a crashed case, never upstream's floor (SKY-751).

    Args:
        monkeypatch: Stands in for upstream's domain module.
    """
    monkeypatch.setattr(autosaddler_runner, "as_domain", SimpleNamespace(sha256_digest=lambda text: "sha256:" + text))
    store = SimpleNamespace(write_json=lambda path, document, kind: document)
    evaluation = _evaluation({"a": 0.5, "b": autosaddler_runner._NO_SCORE_FLOOR}, frozenset({"b"}))
    evaluation.evaluation_id, evaluation.candidate_id, evaluation.purpose = "e", "c", "train_before"
    for observation in evaluation.observations:
        observation.disposition = "task_failure"

    document = autosaddler_runner.AppEvidenceBuilder(store, {}).build(evaluation)

    assert [record["per_repetition"][0]["score"] for record in document["case_records"]] == [0.5, None]


def test_a_scorer_run_failed_status_with_a_score_is_not_a_failed_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A scorer may report the run-failed status with a real score, which counts as a score (SKY-751).

    Args:
        monkeypatch: Stands in for upstream's domain module.
    """
    scored = _evaluation({"a": 0.9, "b": 0.9}, frozenset({"b"}))
    ranking = autosaddler_runner.NoScoreLastRanking(_MeanRanking())

    assert not autosaddler_runner._run_failed(scored)
    assert ranking.select([("scored", scored), ("low", _evaluation({"a": 0.1, "b": 0.1}))])[0] == "scored"
    assert _acceptance(monkeypatch).compare(_evaluation({"a": 0.1, "b": 0.1}), scored).accepted


def test_acceptance_rejects_a_child_with_a_failed_run_case(monkeypatch: pytest.MonkeyPatch) -> None:
    """A crashed child never replaces a fully scored parent; a child that fixes the crash does (SKY-751).

    Args:
        monkeypatch: Stands in for upstream's domain module.
    """
    acceptance = _acceptance(monkeypatch)

    rejected = acceptance.compare(_three(0.3, False), _three(0.9, True))
    fixed = acceptance.compare(_three(0.9, True), _three(0.3, False))

    assert not rejected.accepted
    assert (rejected.before_score, rejected.after_score) == (0.3, 0.9)
    assert rejected.compared_case_ids == ("a", "b", "c")
    assert fixed.accepted
    assert acceptance.compare(_three(0.3, False), _three(0.5, False)).accepted


@pytest.mark.parametrize(
    ("parent", "child"),
    [
        (_evaluation({"a": None}, frozenset({"a"})), _evaluation({"a": None}, frozenset({"a"}))),
        (
            _evaluation({"a": None, "b": 0.5}, frozenset({"a"})),
            _evaluation({"a": 0.5, "b": None}, frozenset({"b"})),
        ),
    ],
    ids=["one-case-both-crash", "each-crashes-on-another-case"],
)
def test_acceptance_rejects_when_no_case_is_valid_on_both_versions(
    monkeypatch: pytest.MonkeyPatch, parent: SimpleNamespace, child: SimpleNamespace
) -> None:
    """Both versions failed and no case is valid on both, so the child is rejected, not an upstream error (SKY-751).

    Args:
        monkeypatch: Stands in for upstream's domain module.
        parent: Parent's training evaluation.
        child: Child's training evaluation.
    """
    verdict = _acceptance(monkeypatch).compare(parent, child)

    assert not verdict.accepted
    assert verdict.reason == "no case has a valid score on both versions"
    assert verdict.compared_case_ids == parent.requested_case_ids


def test_acceptance_checks_the_split_and_cases_as_upstream_does(monkeypatch: pytest.MonkeyPatch) -> None:
    """The wrapper refuses evaluations upstream acceptance refuses, before it records a verdict (SKY-751).

    Args:
        monkeypatch: Stands in for upstream's domain module.
    """
    acceptance = _acceptance(monkeypatch)

    with pytest.raises(ValueError, match="training evaluations only"):
        acceptance.compare(_three(0.3, False, "development"), _three(0.9, True, "development"))
    with pytest.raises(ValueError, match="identical ordered case set"):
        acceptance.compare(_three(0.3, False), _evaluation({"a": 0.9}, frozenset({"a"})))


_HISTORY = ".autosaddler/history"


def _prompt_pack(
    monkeypatch: pytest.MonkeyPatch, history: dict[str, str], run_failed: set[str]
) -> autosaddler_runner.AppPromptPack:
    """Build the app prompt pack with upstream's domain, history and assets stood in.

    Args:
        monkeypatch: Stands in for the upstream modules, which need Python 3.12.
        history: The workspace files upstream's history bundle returns.
        run_failed: Versions with a failed ``[run]`` case in development.

    Returns:
        The prompt pack the runner uses.
    """
    monkeypatch.setattr(
        autosaddler_runner,
        "as_domain",
        SimpleNamespace(
            canonical_json=lambda value: json.dumps(value, sort_keys=True, separators=(",", ":")),
            sha256_digest=lambda text: f"sha256:{len(text)}",
        ),
    )
    monkeypatch.setattr(autosaddler_runner, "HISTORY_ROOT", _HISTORY)
    monkeypatch.setattr(
        autosaddler_runner, "build_history_bundle", lambda store, context: SimpleNamespace(workspace_files=history)
    )
    monkeypatch.setattr(autosaddler_runner, "SessionSpec", SimpleNamespace)
    monkeypatch.setattr(
        autosaddler_runner,
        "resolved_assets",
        lambda kind, skills, prefix: SimpleNamespace(system_context="", task_prompt="", skills=(), provenance=()),
    )
    return autosaddler_runner.AppPromptPack(
        store=None, component_names=["prompt"], objective=None, background=None, run_failed_candidates=run_failed
    )


def test_session_context_and_history_never_show_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Upstream's raw means and case scores read as no score, never the floor, in every file the agent reads (SKY-751).

    Args:
        monkeypatch: Stands in for the upstream modules.
    """
    floor = autosaddler_runner._NO_SCORE_FLOOR
    record = {"train_after_aggregate": (0.5 + floor) / 2, "train_after_case_scores": {"a": 0.5, "b": floor}}
    history = {
        f"{_HISTORY}/iterations/0000.json": json.dumps({"iteration": 0, **record}) + "\n",
        f"{_HISTORY}/diffs/x.patch": "-1e300\n",
        f"{_HISTORY}/manifest.json": json.dumps({"files": {}, "through_sequence": 3}) + "\n",
    }
    pack = _prompt_pack(monkeypatch, history, set())

    files = pack.session(
        "reflect", {"candidate_ids": ["c1"], "train_before_aggregate": -0.25, **record}
    ).workspace_files

    context = json.loads(files[autosaddler_runner._SESSION_CONTEXT_PATH])
    iteration = json.loads(files[f"{_HISTORY}/iterations/0000.json"])
    for document in (context, iteration):
        assert document["train_after_aggregate"] is None
        assert document["train_after_case_scores"] == {"a": 0.5, "b": None}
    assert context["train_before_aggregate"] == -0.25
    assert files[f"{_HISTORY}/diffs/x.patch"] == "-1e300\n"
    manifest = json.loads(files[f"{_HISTORY}/manifest.json"])
    assert manifest["through_sequence"] == 3
    assert manifest["files"] == {
        path: {"sha256": f"sha256:{len(text)}", "bytes": len(text.encode("utf-8"))}
        for path, text in files.items()
        if path.startswith(_HISTORY) and not path.endswith("manifest.json")
    }


def test_a_version_with_a_failed_run_case_is_never_offered_as_a_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Upstream accepts on the training batch only; the evolve session never offers a failed-run version (SKY-751).

    Args:
        monkeypatch: Stands in for the upstream modules.
    """
    history = {f"{_HISTORY}/manifest.json": json.dumps({"files": {}}) + "\n"}
    context = {"candidate_ids": ["seed", "c1"], "component_source_options": {"x": ["c1"], "y": ["seed", "c1"]}}

    spec = _prompt_pack(monkeypatch, history, {"c1"}).session("evolve", context)

    properties = spec.output_schema["properties"]
    assert properties["parent_ids"]["items"]["enum"] == ["seed"]
    assert properties["component_sources"]["properties"] == {"y": {"type": "string", "enum": ["seed"]}}
    rendered = json.loads(spec.workspace_files[autosaddler_runner._SESSION_CONTEXT_PATH])
    assert rendered["candidate_ids"] == ["seed"]
    assert rendered["component_source_options"] == {"y": ["seed"]}
    every = _prompt_pack(monkeypatch, history, {"seed", "c1"}).session("evolve", context)
    assert every.output_schema["properties"]["parent_ids"]["items"]["enum"] == ["seed", "c1"]


def test_a_version_with_a_metric_error_is_still_offered_as_a_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A metric error fails for every version, so its version stays a parent the agent can pick (SKY-751).

    Args:
        monkeypatch: Stands in for the upstream modules.
    """
    evaluator = SimpleNamespace(no_score_candidates=set(), run_failed_candidates=set())
    floor = autosaddler_runner._NO_SCORE_FLOOR
    observations = [
        SimpleNamespace(case_id="a", score=0.9, metadata={}),
        SimpleNamespace(case_id="b", score=floor, metadata={}),
    ]
    autosaddler_runner.AppEvaluator._report_development(evaluator, "c1", "text", None, observations)
    history = {f"{_HISTORY}/manifest.json": json.dumps({"files": {}}) + "\n"}
    context = {"candidate_ids": ["seed", "c1"], "component_source_options": {"x": ["seed", "c1"]}}

    spec = _prompt_pack(monkeypatch, history, evaluator.run_failed_candidates).session("evolve", context)

    assert evaluator.no_score_candidates == {"c1"}
    assert spec.output_schema["properties"]["parent_ids"]["items"]["enum"] == ["seed", "c1"]


def test_mailbox_reads_a_null_parent_score_as_no_score(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The parent sends null for a case with no score; the mailbox reads it as negative infinity, no error (SKY-751).

    Args:
        tmp_path: Working folder with the response file.
        monkeypatch: Working folder and a fixed request id.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(autosaddler_runner.uuid, "uuid4", lambda: SimpleNamespace(hex="r1"))
    (tmp_path / "rpc").mkdir()
    (tmp_path / "rpc" / "r1.json").write_text(json.dumps({"score": None, "info": {"status": "run_failed"}}))

    score, info = autosaddler_runner.EvaluatorMailbox("testnonce", 1.0).evaluate("x", {"id": "a"})

    assert score == float("-inf")
    assert info == {"status": "run_failed"}


_UPSTREAM_POLICIES = """
import autosaddler_runner as runner
from autosaddler.v2.core import domain as d, policies as p


def evaluation(name, scores, split, status="run_failed"):
    observations = tuple(
        d.Observation.create(
            candidate_id=d.sha256_digest(name), case_id=case, split=split, repetition=0,
            disposition="task_failure", score=runner._NO_SCORE_FLOOR if score is None else score,
            evaluator_fingerprint="f", cost=d.Cost(rollouts=1),
            metadata={"scorer_feedback": {"status": status} if score is None else {}},
        )
        for case, score in scores
    )
    return d.Evaluation(
        evaluation_id=d.sha256_digest(name + split), candidate_id=d.sha256_digest(name), split=split,
        purpose="development" if split == "development" else "train_before", iteration=0,
        requested_case_ids=tuple(case for case, _ in scores), observations=observations,
        artifact_dir=d.ArtifactRef(uri="x", kind="k"),
    )


acceptance = runner.NoScoreRejectedAcceptance(p.MatchedValidStrictImprovement())
one = acceptance.compare(evaluation("s", [("a", None)], "train"), evaluation("c", [("a", None)], "train"))
two = acceptance.compare(
    evaluation("s", [("a", None), ("b", 0.5)], "train"), evaluation("c", [("a", 0.5), ("b", None)], "train")
)
better = acceptance.compare(
    evaluation("s", [("a", None), ("b", 0.2)], "train"), evaluation("c", [("a", None), ("b", 0.5)], "train")
)
crashed = acceptance.compare(
    evaluation("s", [("a", 0.2), ("b", 0.2)], "train"), evaluation("c", [("a", None), ("b", 0.9)], "train")
)
ranking = runner.NoScoreLastRanking(p.MeanDevelopmentRanking())
seed = evaluation("s", [("a", None)], "development")
print(one.accepted, one.compared_case_ids, two.accepted, two.compared_case_ids)
print(better.accepted, better.before_score, better.after_score, crashed.accepted, crashed.reason)
print(ranking.select([("seed", seed), ("child", evaluation("c", [("a", None)], "development"))])[0])
print(ranking.select([("seed", seed), ("child", evaluation("c", [("a", 0.4), ("b", None)], "development"))])[0])
scored_seed = evaluation("s", [("a", 0.2), ("b", 0.2)], "development")
print(ranking.select([("seed", scored_seed), ("child", evaluation("c", [("a", 0.9), ("b", None)], "development"))])[0])
metric = [
    (name, evaluation(name, [("a", score), ("b", None)], "development", "metric_error"))
    for name, score in (("seed", 0.2), ("best", 0.9), ("worse", 0.1))
]
print(ranking.select(metric)[0])
"""


def test_upstream_policies_handle_the_no_score_floor(tmp_path: Path) -> None:
    """Check that crashed versions never win under upstream's policies and the floor (SKY-751).

    Args:
        tmp_path: Folder with the runner files and the probe script.
    """
    python = _upstream_python()
    if python is None:
        pytest.skip(f"set {_PYTHON_ENV} to a Python 3.12 interpreter with the pinned autosaddler package")
    for name, text in _runner_files().items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "probe.py").write_text(_UPSTREAM_POLICIES)

    run = subprocess.run([python, "probe.py"], cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False)

    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == [
        "False ('a',) False ('a', 'b')",
        "True 0.2 0.5 False the child has a failed [run] entry",
        "seed",
        "seed",
        "seed",
        "best",
    ]


def test_runner_git_refuses_a_bare_repository_layout(
    planted_bare_repo: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner's git helper does not treat a bare-repository layout as a repository (SKY-812).

    Args:
        planted_bare_repo: Fixture.
        monkeypatch: Pytest fixture.
    """
    repo, _ = planted_bare_repo
    with pytest.raises(RuntimeError, match=r"safe\.bareRepository"):
        autosaddler_runner._git_output(repo, "rev-parse", "--git-dir")
    monkeypatch.setattr(repo_tree, "SAFE_GIT", ())
    assert autosaddler_runner._git_output(repo, "rev-parse", "--git-dir").strip() == "."
