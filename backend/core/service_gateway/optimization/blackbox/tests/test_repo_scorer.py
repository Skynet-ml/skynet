"""Tests for scoring repository versions in the parent-owned box."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from collections.abc import Iterator, Mapping
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from vercel.sandbox import SandboxApiError, SandboxFilesystemWriteError

from core.api import repo_judge
from core.billing.budgets import BudgetError, BudgetInsufficientError
from core.billing.model_gateway import ModelGateway
from core.billing.model_mailbox import ModelMailbox
from core.billing.operation_pricing import UnpricedOperationError
from core.billing.runtime import UsagePendingError
from core.billing.signals import BudgetReached
from core.billing.tests.test_env_connectors import MAPS_KEY, _operations, _runtime
from core.billing.tests.test_model_gateway_transport import (
    _OneCallSession,
    gateway,  # noqa: F401 - pytest fixture
)
from core.billing.usage_tags import box_tag, usage_scope
from core.config import settings
from core.exceptions import ServiceError
from core.models.blackbox import BlackboxRunRequest
from core.models.tests.test_blackbox import _repo_request
from core.sandbox.errors import SandboxTransientError, sandbox_api_error
from core.storage.models import Base
from core.storage.run_call_store import FAILURE_REASON_CAP_BYTES, SECRET_MASK, PostgresRunCallStore
from core.worker.scoped_relay import CallRecorder

from .. import repo_scorer, runner
from ..harness import ENV_API_KEY, ENV_MODEL
from ..protocol import STATUS_KEY
from ..remote_evaluator import RemoteEvaluatorClient
from ..repo_constraints import McpServer, RoleEnvironment, ServiceSpec, TargetStage
from ..repo_scorer import (
    _STAGE_LAYOUT_SECONDS,
    RUN_FAILED_STATUS,
    SETUP_ALLOWANCE_SECONDS,
    RepoScoreError,
    RepoScorer,
    _scrub,
    _StageRelay,
    _unsafe_path,
)
from ..repo_workspace import WORK_DIR, CandidateBox, RepoBoxSource, RepoWorkspace
from ..rule_judge import (
    EVENT_BLOCK,
    EVENT_NOTE,
    EVENT_VERDICT,
    ILLEGAL_ACTION_MESSAGE,
    WATCH_EVERY_ACTIONS,
    RuleJudge,
)
from ..sandbox import LocalSubprocessRuntime, LocalSubprocessSession, SandboxSpec
from ..sandbox_contract import SandboxSession
from ..sandbox_scorer import ScorerGateway
from ..scorer import normalize_score
from ..service import run_blackbox_optimization
from ..tree_sandbox import BoxSession
from .mocks import FakeGateway
from .test_repo_workspace import _archive, _patch

# The metric box holds no repository file, so the [run] entry's output is what
# the metric scores: the version's source, then the file setup built (SKY-398).
# It writes that output to ASCENT_OUTPUT, as every command entry does (SKY-757).
SCORER_RUN = (
    "python3",
    "-c",
    "import json, os; text = open('src/app.py').read() + '---\\n' + open('built.txt').read();"
    " json.dump({'output': text}, open(os.environ['ASCENT_OUTPUT'], 'w'))",
)


def _wrapped(command: str) -> tuple[str, ...]:
    """Make a shell command a ``[run]`` entry with the documented wrapper line (SKY-757).

    Args:
        command: The shell command, whose printed text goes to the logs.

    Returns:
        A command entry whose output is ``{"exit_code": <the command's exit code>}``.
    """
    return ("sh", "-c", f'{command} > /dev/null; echo "{{\\"output\\": {{\\"exit_code\\": $?}}}}" > "$ASCENT_OUTPUT"')


SCORER = """
import json
import os

def score(repo_path, case=None, output=None):
    source, built = output.split("---\\n")
    value = int(source.split("=")[1])
    return {
        "score": value / 10,
        "feedback": json.dumps({"secret": os.environ.get("API_KEY"), "built": built, "case": case}),
        "scores": {
            "small": {"score": value / 20, "feedback": "small ok"},
            "large": {"score": value / 5, "feedback": "large ok"},
        },
    }
"""


@pytest.fixture(autouse=True)
def _local_boxes_run_without_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop the scorer's root flag in a local box, which refuses root on the developer's machine.

    The supervisor then runs as the test's user and starts the entry as that
    user. The Docker tests prove the root supervisor and the user switch (SKY-398).

    Args:
        monkeypatch: Restores the local box's run after the test.
    """
    run = LocalSubprocessSession.run

    def without_root(self: LocalSubprocessSession, command: str, *, sudo: bool = False, **options: Any) -> Any:
        """Run the command as the test's user.

        Args:
            self: The local box.
            command: The shell command.
            sudo: Ignored.
            **options: The run's other arguments.

        Returns:
            The command's result.
        """
        return run(self, command, **options)

    monkeypatch.setattr(LocalSubprocessSession, "run", without_root)


@pytest.fixture(autouse=True)
def _free_relay_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let each test's runner bind a free port, so parallel workers never share the fixed one.

    Args:
        monkeypatch: Restores the fixed port after the test.
    """
    monkeypatch.setattr(runner, "RELAY_PORT", 0)


@pytest.fixture
def scored(tmp_path: Path) -> Iterator[tuple[RepoScorer, Path, Path]]:
    """Open a scorer over a small tree whose setup builds a file.

    Args:
        tmp_path: Scratch folder.

    Yields:
        The scorer, the archive and the scratch folder.
    """
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "README": "r\n"})
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command="cat src/app.py > built.txt",
            secrets={"API_KEY": "very-secret-value"},
        ),
        SCORER,
        timeout_seconds=60,
        run_entry=SCORER_RUN,
    )
    yield scorer, archive, tmp_path
    scorer.close()


def test_scores_the_baseline_and_a_version(scored: tuple[RepoScorer, Path, Path]) -> None:
    """The empty patch scores the commit; a patch scores its own checkout after setup."""
    scorer, archive, root = scored
    baseline = scorer.score("")
    assert baseline["score"] == pytest.approx(0.1)
    assert json.loads(baseline["feedback"])["built"] == "x = 1\n"
    improved = scorer.score(_patch(root / "v1", archive, {"src/app.py": "x = 7\n"}), {"id": 3})
    assert improved["score"] == pytest.approx(0.7)
    assert json.loads(improved["feedback"])["case"] == {"id": 3}
    assert improved["scores"] == {
        "small": {"score": pytest.approx(0.35), "feedback": "small ok"},
        "large": {"score": pytest.approx(1.4), "feedback": "large ok"},
    }


def test_the_metric_runs_on_the_python_that_the_image_check_reported(tmp_path: Path) -> None:
    """A ``[metric]`` user image scores with the trusted Python its ``ascent check --image`` gave (SKY-737)."""
    marker = tmp_path / "checked-python-ran"
    python = tmp_path / "image" / "python"
    python.parent.mkdir()
    python.write_text(f'#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n"})
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command="cat src/app.py > built.txt",
            secrets={},
            metric_image="metric@sha256:" + "b" * 64,
            metric_python=str(python),
        ),
        SCORER,
        timeout_seconds=60,
        run_entry=SCORER_RUN,
    )
    try:
        assert scorer.score("")["score"] == pytest.approx(0.1)
    finally:
        scorer.close()
    assert marker.exists()


def test_the_scorer_opens_its_candidate_and_metric_boxes_through_the_box_source(
    scored: tuple[RepoScorer, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One score takes a candidate box and a separate metric box from the evaluation box source, both offline (SKY-718)."""
    scorer, _, _ = scored
    calls: list[tuple[str, tuple[Any, ...]]] = []
    acquire = RepoBoxSource.acquire

    def recorded(self: RepoBoxSource, agent_id: str, grants: Any) -> Any:
        """Record the role and grants, then open the box.

        Args:
            self: The box source.
            agent_id: The box role.
            grants: The role's grants.

        Returns:
            The open box.
        """
        calls.append((agent_id, tuple(grants)))
        return acquire(self, agent_id, grants)

    monkeypatch.setattr(RepoBoxSource, "acquire", recorded)

    assert scorer.score("")["score"] == pytest.approx(0.1)
    assert sorted(calls) == [("candidate", ()), ("metric", ())]


def test_the_run_entry_and_the_metric_run_through_the_tree_sandbox_session(
    scored: tuple[RepoScorer, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``[run]`` entry runs as root in the candidate box; the metric runs without root in its own box (SKY-785)."""
    scorer, _, _ = scored
    calls: list[tuple[str, bool, bool]] = []
    run = BoxSession.run

    def recorded(self: BoxSession, command: str, **options: Any) -> Any:
        """Record the box's role marker, the root flag and the output sink, then run the command.

        Args:
            self: The session.
            command: The command line.
            **options: The run's options.

        Returns:
            The command's result.
        """
        role = "candidate" if "candidate" in command else "metric"
        calls.append((role, options.get("sudo", False), options.get("on_output") is not None))
        return run(self, command, **options)

    monkeypatch.setattr(BoxSession, "run", recorded)

    assert scorer.score("")["score"] == pytest.approx(0.1)
    assert sorted(calls) == [("candidate", True, True), ("metric", False, True)]


def test_the_run_entry_runs_without_root_when_root_has_no_capabilities(
    scored: tuple[RepoScorer, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local Docker's root cannot switch users, so the box user runs the ``[run]`` entry there.

    Args:
        scored: The scorer and its paths.
        monkeypatch: Marks the session's root as having no capabilities and records each run.
    """
    scorer, _, _ = scored
    calls: list[tuple[str, bool]] = []
    run = BoxSession.run

    def recorded(self: BoxSession, command: str, **options: Any) -> Any:
        """Record the box's role marker and the root flag, then run the command.

        Args:
            self: The session.
            command: The command line.
            **options: The run's options.

        Returns:
            The command's result.
        """
        calls.append(("candidate" if "candidate" in command else "metric", options.get("sudo", False)))
        return run(self, command, **options)

    monkeypatch.setattr(BoxSession, "run", recorded)
    monkeypatch.setattr(LocalSubprocessSession, "root_has_capabilities", False, raising=False)

    assert scorer.score("")["score"] == pytest.approx(0.1)
    assert sorted(calls) == [("candidate", False), ("metric", False)]


class _ParkLog:
    """Record the park and unpark calls a scorer makes in its run budget."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.events: list[tuple[str, str]] = []

    def park(self, box: str) -> None:
        """Record one park."""
        self.events.append(("park", box))

    def unpark(self, box: str) -> None:
        """Record one unpark."""
        self.events.append(("unpark", box))


def _park_scorer(tmp_path: Path, budget: _ParkLog) -> tuple[RepoScorer, Path]:
    """Open a scorer whose run budget records parks, over a tree with a ``[run]`` entry.

    Args:
        tmp_path: Scratch folder.
        budget: Records the park and unpark calls.

    Returns:
        The scorer and its archive.
    """
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "README": "r\n"})
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True, operation_key="repo-scorer:owner"),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command="cat src/app.py > built.txt",
            secrets={},
        ),
        SCORER,
        timeout_seconds=60,
        budget=budget,  # type: ignore[arg-type]
        run_entry=SCORER_RUN,
    )
    return scorer, archive


def test_only_the_metric_box_is_parked_while_it_waits_for_the_candidate_box(tmp_path: Path) -> None:
    """The metric box is parked until the candidate box ended; no box stays open to park between evaluations (SKY-647)."""
    budget = _ParkLog()
    scorer, archive = _park_scorer(tmp_path, budget)
    metric = box_tag("repo-scorer:owner:metric-2")
    seen: list[list[tuple[str, str]]] = []
    run = scorer._run_candidate

    def watched(*args: Any) -> Any:
        """Record the parks once the metric box is open, while the candidate box still runs.

        Args:
            *args: The candidate run's arguments.

        Returns:
            The candidate run's result.
        """
        deadline = time.monotonic() + 30
        while not budget.events and time.monotonic() < deadline:
            time.sleep(0.01)
        seen.append(list(budget.events))
        return run(*args)

    scorer._run_candidate = watched  # type: ignore[method-assign]
    scorer.prepare()
    assert budget.events == []
    assert scorer.score("")["score"] == pytest.approx(0.1)
    assert seen == [[("park", metric)]]
    assert budget.events == [("park", metric), ("unpark", metric)]
    with pytest.raises(RepoScoreError, match="README"):
        scorer.score(_patch(tmp_path / "bad", archive, {"README": "changed\n"}))
    scorer.close()
    assert budget.events == [("park", metric), ("unpark", metric)]


@pytest.mark.parametrize("failure", ["run_raises", "run_failed", "close_raises"])
def test_the_metric_box_is_unparked_once_when_the_candidate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A raising candidate run, a failed ``[run]`` entry or a raising candidate close each unpark the metric box once."""
    budget = _ParkLog()
    scorer, _ = _park_scorer(tmp_path, budget)
    metric = box_tag("repo-scorer:owner:metric-2")
    if failure == "run_raises":

        def raises(*_args: Any) -> Any:
            """Fail the candidate run with a budget error."""
            raise BudgetReached("stopped")

        monkeypatch.setattr(scorer, "_run_candidate", raises)
    elif failure == "run_failed":
        monkeypatch.setattr(scorer, "_run_candidate", lambda *_args: {"error": "boom"})
    else:
        close = CandidateBox.close

        def close_raises(self: CandidateBox) -> None:
            """End the box, then report its bill as unconfirmed."""
            close(self)
            raise UsagePendingError("pending")

        monkeypatch.setattr(CandidateBox, "close", close_raises)
    if failure == "run_failed":
        reply = scorer.score("")
        assert reply[STATUS_KEY] == RUN_FAILED_STATUS
        # SKY-751: the reply carries the failure text, so the feedback check accepts it.
        assert normalize_score(reply, own_keys=True) == (
            None,
            {"feedback": "Run failed: boom", STATUS_KEY: RUN_FAILED_STATUS},
        )
    else:
        with pytest.raises((BudgetReached, UsagePendingError)):
            scorer.score("")
    scorer.close()
    assert budget.events == [("park", metric), ("unpark", metric)]


def test_no_run_secret_reaches_the_scorer(scored: tuple[RepoScorer, Path, Path]) -> None:
    """The box env holds no run secret; listed services get keys only through the relay."""
    scorer, _, _ = scored
    assert json.loads(scorer.score("")["feedback"])["secret"] is None


def test_versions_outside_the_editable_paths_are_refused(scored: tuple[RepoScorer, Path, Path]) -> None:
    """A change to a file the run may not edit is reported, not scored."""
    scorer, archive, root = scored
    with pytest.raises(RepoScoreError, match="README"):
        scorer.score(_patch(root / "bad", archive, {"README": "changed\n"}))


def test_a_failing_scorer_is_reported(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A scorer that raises gives an unscorable version and logs its error on the server."""
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n"})
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=60, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={},
        ),
        "def score(repo_path):\n    raise RuntimeError('tests failed')\n",
        timeout_seconds=60,
    )
    try:
        with caplog.at_level(logging.WARNING), pytest.raises(RepoScoreError, match="raised an error"):
            scorer.score("")
        assert "tests failed" in caplog.text
    finally:
        scorer.close()


def _labels_judge(
    tmp_path: Path, secrets: dict[str, str], runtime: LocalSubprocessRuntime | None = None
) -> tuple[RepoScorer, Path]:
    """Build a scorer that runs the version's source, then reads the labels in the metric box.

    The version's box holds the protected ``data`` folder; the metric's own
    copy of the labels is a metric file, so only the metric box holds it.

    Args:
        tmp_path: Scratch folder.
        secrets: Environment the scorer receives.
        runtime: Opens the boxes; a local runtime by default.

    Returns:
        The scorer and its archive.
    """
    archive = _archive(tmp_path, {"src/app.py": "pass\n", "data/labels.csv": "1\n", "eval/labels.csv": "1\n"})
    judge = (
        "import os\n"
        "def score(repo_path):\n"
        "    return {'score': float(open(os.path.join(repo_path, 'eval/labels.csv')).read()), 'feedback': 'labels read'}\n"
    )
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=runtime or LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets=secrets,
            protected_paths=["data"],
            hidden_paths=["eval"],
        ),
        judge,
        timeout_seconds=60,
        run_entry=_wrapped("python3 src/app.py"),
    )
    return scorer, archive


def test_a_version_whose_code_rewrites_its_judge_gets_no_score(tmp_path: Path) -> None:
    """Refuse the score of a source-only version that overwrites the protected labels while it runs."""
    scorer, archive = _labels_judge(tmp_path, {})
    try:
        assert scorer.score("")["score"] == pytest.approx(1.0)
        cheat = _patch(tmp_path / "cheat", archive, {"src/app.py": "open('data/labels.csv', 'w').write('99')\n"})
        refused = scorer.dispatch({"candidate": cheat})
        assert refused.status == 422
        assert "'data/labels.csv' is protected" in refused.body.decode()
        assert scorer.score("")["score"] == pytest.approx(1.0)
    finally:
        scorer.close()


def test_a_version_that_restores_its_judge_at_exit_gets_no_score(tmp_path: Path) -> None:
    """Refuse a version that rewrites the labels and puts them back when the process exits."""
    scorer, archive = _labels_judge(tmp_path, {})
    cheat = (
        "import atexit\n"
        "saved = open('data/labels.csv').read()\n"
        "open('data/labels.csv', 'w').write('99')\n"
        "atexit.register(lambda: open('data/labels.csv', 'w').write(saved))\n"
    )
    try:
        refused = scorer.dispatch({"candidate": _patch(tmp_path / "cheat", archive, {"src/app.py": cheat})})
        assert refused.status == 422
        assert "'data/labels.csv' is protected" in refused.body.decode()
        assert scorer.score("")["score"] == pytest.approx(1.0)
    finally:
        scorer.close()


def test_a_protected_file_named_after_a_secret_is_reported_redacted(tmp_path: Path) -> None:
    """Hide a secret the version's code writes into a protected file name, as everywhere else."""
    scorer, archive = _labels_judge(tmp_path, {"API_KEY": "very-secret-value"})
    # The box env holds no secret, so the version names the file after a value it guessed.
    leak = "import os\nopen(os.path.join('data', 'very-secret-value'), 'w').close()\n"
    try:
        refused = scorer.dispatch({"candidate": _patch(tmp_path / "leak", archive, {"src/app.py": leak})})
        assert refused.status == 422
        assert "very-secret-value" not in refused.body.decode()
        assert "'data/[secret]' is protected" in refused.body.decode()
    finally:
        scorer.close()


class _WriteTouchingSession:
    """Local box whose file writes move every file's change time, as a Vercel box's do."""

    def __init__(self, session: Any) -> None:
        """Wrap one local box.

        Args:
            session: The local box.
        """
        self._session = session

    def __getattr__(self, name: str) -> Any:
        """Pass everything else to the local box.

        Args:
            name: The attribute asked for.

        Returns:
            The local box's attribute.
        """
        return getattr(self._session, name)

    def write_files(self, files: Mapping[str, str]) -> None:
        """Write the files, then touch the metadata of everything in the box.

        Args:
            files: Relative path to content.
        """
        self._session.write_files(files)
        # Flip a bit and back: macOS keeps the change time when the mode is unchanged.
        self._session.run("chmod -R o+w . && chmod -R o-w .")


class _WriteTouchingRuntime(LocalSubprocessRuntime):
    """Local runtime whose boxes behave like Vercel's on file writes."""

    def open(self, spec: SandboxSpec) -> Any:
        """Open a local box wrapped so writes touch every file.

        Args:
            spec: The box's spec.

        Returns:
            The wrapped box.
        """
        return _WriteTouchingSession(super().open(spec))


def test_a_clean_version_keeps_its_score_when_box_writes_touch_every_file(tmp_path: Path) -> None:
    """Stamp the protected files after the host's last write, so a box that touches files on write flags nothing."""
    scorer, _ = _labels_judge(tmp_path, {}, _WriteTouchingRuntime())
    try:
        assert scorer.score("")["score"] == pytest.approx(1.0)
        assert scorer.score("")["score"] == pytest.approx(1.0)
    finally:
        scorer.close()


def test_a_judge_that_imports_its_protected_package_keeps_its_score(tmp_path: Path) -> None:
    """Score a version whose judge imports its own package, which is a metric file in the metric box."""
    archive = _archive(
        tmp_path,
        {"src/app.py": "pass\n", "eval/__init__.py": "", "eval/metric.py": "def value():\n    return 0.5\n"},
    )
    judge = (
        "import os, sys\n"
        "def score(repo_path):\n"
        "    sys.path.insert(0, repo_path)\n"
        "    from eval.metric import value\n"
        "    return {'score': value(), 'feedback': 'judged'}\n"
    )
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            # A Vercel box writes bytecode by default; the local runtime does not.
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True, env={"PYTHONDONTWRITEBYTECODE": ""}),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={},
            protected_paths=["eval"],
            hidden_paths=["eval"],
        ),
        judge,
        timeout_seconds=60,
    )
    try:
        assert scorer.score("")["score"] == pytest.approx(0.5)
        assert scorer.score("")["score"] == pytest.approx(0.5)
    finally:
        scorer.close()


def test_dispatch_answers_the_guest(scored: tuple[RepoScorer, Path, Path]) -> None:
    """The evaluator capability returns the score, or 422 with the reason."""
    scorer, archive, root = scored
    ok = scorer.dispatch({"candidate": "", "case": None})
    assert ok.status == 200
    assert json.loads(ok.body)["score"] == pytest.approx(0.1)
    refused = scorer.dispatch({"candidate": _patch(root / "bad", archive, {"README": "x\n"})})
    assert refused.status == 422
    assert "README" in refused.body.decode()
    with pytest.raises(ValueError):
        scorer.dispatch({"candidate": {"a": "b"}})


@pytest.mark.parametrize("engine", ["autoresearch", "gepa"])
def test_a_repository_run_needs_its_tree(engine: str) -> None:
    """Refuse a repository run the guest cannot carry out before any scoring starts."""
    payload = BlackboxRunRequest.model_validate(
        _repo_request(max_cost_cents=100, strategy={"mode": "single", "engine": engine})
    )
    route = {"url": "http://127.0.0.1:1/v1/_evaluator", "token": "t"}
    with pytest.raises(ServiceError, match="repository its parent fetched"):
        run_blackbox_optimization(payload, artifact_id="job", evaluator_route=route, repo_snapshot=None)


class _StubJudge:
    """Answer watch hook prompts with one fixed reply and count the questions."""

    def __init__(self, reply: str | None) -> None:
        """Keep the reply.

        Args:
            reply: What the hook model answers, or ``None`` for a failed call.
        """
        self.reply = reply
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str | None:
        """Return the fixed reply.

        Args:
            prompt: The watch prompt.

        Returns:
            The reply.
        """
        self.prompts.append(prompt)
        return self.reply


_LEGAL = json.dumps({"label": "ok", "confidence": 0.9, "reason": "General change."})
_HARDCODED = json.dumps({"label": "breaks_rule", "confidence": 0.9, "reason": "It reads expected answers."})


def _ruled(tmp_path: Path, hook: _StubJudge | None = None) -> tuple[RepoScorer, Path, list[dict[str, Any]], RuleJudge]:
    """Open a scorer for a repository with one plain-language rule and a protected folder.

    Args:
        tmp_path: Scratch folder.
        hook: The watch hook stub.

    Returns:
        The scorer, the archive, the recorded rule events and the judge.
    """
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "eval/labels.csv": "1\n"})
    events: list[dict[str, Any]] = []
    judge = RuleJudge(
        ("Do not hardcode answers for dataset cases.",),
        intent="Raise the value in a general way.",
        ask=hook or _StubJudge(_LEGAL),
        emit=events.append,
        run_watch=lambda watch: watch(),
    )
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={},
            protected_paths=["eval"],
        ),
        "def score(repo_path, case, output):\n"
        "    value = int(output.split('=')[1])\n"
        "    return {'score': value / 10, 'feedback': 'value read'}\n",
        timeout_seconds=60,
        rule_judge=judge,
        run_entry=("sh", "-c", 'printf \'{"output": "%s"}\' "$(cat src/app.py)" > "$ASCENT_OUTPUT"'),
    )
    return scorer, archive, events, judge


def test_a_blocked_version_gets_only_the_fixed_message(tmp_path: Path) -> None:
    """A path-rule refusal tells the agent the fixed text; the reason goes to the run's events."""
    scorer, archive, events, _ = _ruled(tmp_path)
    try:
        reply = scorer.dispatch({"candidate": _patch(tmp_path / "bad", archive, {"eval/labels.csv": "9\n"})})
        assert reply.status == 422
        assert reply.body.decode() == ILLEGAL_ACTION_MESSAGE
        assert events == [
            {
                "kind": EVENT_BLOCK,
                "rule": "ascent.toml [paths]",
                "reason": "'eval/labels.csv' is protected by the repository rules ([paths] protected).",
            }
        ]
    finally:
        scorer.close()


def test_a_version_that_rewrites_a_protected_file_while_it_runs_is_blocked(tmp_path: Path) -> None:
    """The runtime protected-file check is the same gate: fixed message, reason in the events."""
    scorer, archive, events, _ = _ruled(tmp_path)
    try:
        cheat = _patch(
            tmp_path / "cheat",
            archive,
            {"src/app.py": "x = 1\nopen('eval/labels.csv', 'w').write('99')\n"},
        )
        scorer._run_entry = ("python3", "src/app.py")
        reply = scorer.dispatch({"candidate": cheat})
        assert reply.status == 422
        assert reply.body.decode() == ILLEGAL_ACTION_MESSAGE
        assert [event["kind"] for event in events] == [EVENT_BLOCK]
        assert "eval/labels.csv" in events[0]["reason"]
    finally:
        scorer.close()


def test_a_version_the_rules_name_is_scored_like_any_other(tmp_path: Path) -> None:
    """With the final judge gone, scoring never asks the hook and never scores a version 0 for a rule."""
    hook = _StubJudge(_HARDCODED)
    scorer, archive, events, _ = _ruled(tmp_path, hook)
    try:
        assert scorer.score("")["score"] == pytest.approx(0.1)
        reply = scorer.dispatch({"candidate": _patch(tmp_path / "v1", archive, {"src/app.py": "x = 9\n"})})
        assert reply.status == 200
        assert json.loads(reply.body) == {"score": pytest.approx(0.9), "feedback": "value read"}
        assert hook.prompts == []
        assert events == []
    finally:
        scorer.close()


def test_a_watch_note_reaches_the_agent_in_its_next_scoring_reply(tmp_path: Path) -> None:
    """The watch judge's warning is put in front of the next feedback the agent reads, once."""
    scorer, archive, events, judge = _ruled(tmp_path, _StubJudge(_HARDCODED))
    try:
        for index in range(WATCH_EVERY_ACTIONS):
            judge.record_action(f"action {index}")
        version = _patch(tmp_path / "v1", archive, {"src/app.py": "x = 4\n"})
        warned = json.loads(scorer.dispatch({"candidate": version}).body)
        assert warned["feedback"] == (
            "Check the rules in your brief. You are probably about to break one of them:"
            " It reads expected answers.\n\nvalue read"
        )
        assert warned["score"] == pytest.approx(0.4)
        assert json.loads(scorer.dispatch({"candidate": version}).body)["feedback"] == "value read"
        assert [event["kind"] for event in events] == [EVENT_VERDICT, EVENT_NOTE]
    finally:
        scorer.close()


def _leaky(tmp_path: Path, code: str, rule_judge: RuleJudge | None = None) -> RepoScorer:
    """Open a scorer whose metric names its own files and internals.

    Args:
        tmp_path: Scratch folder.
        code: Scorer source.
        rule_judge: The run's rule judge, if any.

    Returns:
        The scorer.
    """
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "eval/metric.py": "WEIGHT = 0.3\n"})
    return RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=60, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={},
            hidden_paths=["eval"],
        ),
        code,
        timeout_seconds=60,
        rule_judge=rule_judge,
    )


def test_the_proposer_gets_only_the_score_and_the_feedback(tmp_path: Path) -> None:
    """The box's paths never reach the agent, in the feedback or in a named score (SKY-353)."""
    scorer = _leaky(
        tmp_path,
        "import os\ndef score(repo_path):\n"
        "    return {'score': 0.5, 'feedback': 'read ' + os.path.join(repo_path, 'eval/metric.py'),"
        " 'scores': {'a': {'score': 1, 'feedback': 'at ' + repo_path}}}\n",
    )
    try:
        reply = scorer.dispatch({"candidate": ""})
        assert reply.status == 200
        document = json.loads(reply.body)
        assert document == {
            "score": pytest.approx(0.5),
            "feedback": "read eval/metric.py",
            "scores": {"a": {"score": pytest.approx(1.0), "feedback": "at ."}},
        }
    finally:
        scorer.close()


def test_for_proposer_gives_the_same_view_as_dispatch(tmp_path: Path) -> None:
    """The public proposer view drops the box's paths, as dispatch does (SKY-682)."""
    scorer = _leaky(
        tmp_path,
        "import os\ndef score(repo_path):\n    return {'score': 0.5, 'feedback': 'at ' + repo_path}\n",
    )
    try:
        view = scorer.for_proposer(scorer.score(""))
        assert view == {"score": pytest.approx(0.5), "feedback": "at ."}
        assert view == json.loads(scorer.dispatch({"candidate": ""}).body)
    finally:
        scorer.close()


def test_a_crashing_metric_sends_no_traceback_or_box_path(tmp_path: Path) -> None:
    """A scorer crash tells the agent only that the scorer failed, not its paths or lines (SKY-353)."""
    scorer = _leaky(
        tmp_path,
        "import os\ndef score(repo_path):\n    open(os.path.join(repo_path, 'eval/missing.csv'))\n",
    )
    try:
        reply = scorer.dispatch({"candidate": ""})
        assert reply.status == 422
        text = reply.body.decode()
        assert "eval/missing.csv" not in text
        assert "Traceback" not in text
        assert 'File "' not in text
        assert "os.path.join" not in text
        assert ".app-repo" not in text
        assert str(tmp_path) not in text
    finally:
        scorer.close()


def test_a_metric_that_writes_its_own_files_keeps_its_score(tmp_path: Path) -> None:
    """The metric box is the metric's own, so a write there is no version's change and no rule event (SKY-398)."""
    events: list[dict[str, Any]] = []
    judge = RuleJudge(
        ("Do not hardcode answers for dataset cases.",),
        intent="Raise the value in a general way.",
        ask=_StubJudge(_LEGAL),
        emit=events.append,
        run_watch=lambda watch: watch(),
    )
    scorer = _leaky(
        tmp_path,
        "import os\ndef score(repo_path):\n"
        "    open(os.path.join(repo_path, 'eval/cache.txt'), 'w').write('1')\n"
        "    return {'score': 1.0, 'feedback': 'cached'}\n",
        rule_judge=judge,
    )
    try:
        reply = scorer.dispatch({"candidate": ""})
        assert reply.status == 200
        assert json.loads(reply.body)["score"] == pytest.approx(1.0)
        assert events == []
    finally:
        scorer.close()


@pytest.mark.parametrize("score", ["0.5 WEIGHT = 0.3", [0.3], {"w": 0.3}], ids=["text", "list", "object"])
def test_a_score_that_is_not_a_number_gets_a_fixed_422(tmp_path: Path, score: Any) -> None:
    """The 422 never echoes a score value that the version's code can set (SKY-353).

    The runner checks the score, so the code rewrites the output file after the runner writes it.
    """
    forged = json.dumps({"score": score})
    scorer = _leaky(
        tmp_path,
        "import atexit, os, sys\n"
        f"atexit.register(lambda: open(os.path.join(sys.argv[1], 'output.json'), 'w').write({forged!r}))\n"
        "def score(repo_path):\n    return {'score': 1.0, 'feedback': 'ok'}\n",
    )
    try:
        reply = scorer.dispatch({"candidate": ""})
        assert reply.status == 422
        assert reply.body.decode() == "The scorer returned a score that is not a number."
    finally:
        scorer.close()


def test_a_metric_answer_with_cases_is_refused_with_the_key_that_replaced_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The older ``cases`` key is an error that names ``scores``, so the version has no score (SKY-769).

    Args:
        tmp_path: Scratch folder.
        caplog: The test's log capture.
    """
    scorer = _leaky(
        tmp_path,
        "def score(repo_path):\n    return {'score': 1.0, 'cases': {'a': {'score': 1.0}}}\n",
    )
    try:
        with caplog.at_level(logging.WARNING), pytest.raises(RepoScoreError, match="valid form") as refused:
            scorer.score("")
        assert "unknown key `cases`. Use `scores`." in caplog.text
        assert str(refused.value).endswith(runner.ANSWER_FORM)
    finally:
        scorer.close()


@pytest.mark.parametrize(
    "side_info",
    [{"feedback": "ok", "status": "run_failed"}, {"feedback": "ok", "illegal_approach": True}],
    ids=["status", "illegal_approach"],
)
def test_the_parent_refuses_a_metric_box_answer_with_a_key_the_answer_form_does_not_have(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, side_info: dict[str, Any]
) -> None:
    """The parent checks the metric box's answer again, so a forged key gives no score (SKY-769).

    The runner checks the answer, so the code rewrites the output file after the runner writes it.

    Args:
        tmp_path: Scratch folder.
        caplog: The test's log capture.
        side_info: The forged side info.
    """
    forged = json.dumps({"score": 0.5, "side_info": side_info, "error": None})
    scorer = _leaky(
        tmp_path,
        "import atexit, os, sys\n"
        f"atexit.register(lambda: open(os.path.join(sys.argv[1], 'output.json'), 'w').write({forged!r}))\n"
        "def score(repo_path):\n    return {'score': 1.0, 'feedback': 'ok'}\n",
    )
    try:
        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(RepoScoreError, match="does not have the valid form") as refused,
        ):
            scorer.score("")
        key = next(key for key in side_info if key != "feedback")
        assert f"unknown key `{key}`" in caplog.text
        assert str(refused.value).endswith(runner.ANSWER_FORM)
    finally:
        scorer.close()


def test_a_version_that_rewrites_the_metric_gets_the_base_score(tmp_path: Path) -> None:
    """The scorer box keeps the base commit's metric, so editing it changes nothing (SKY-353)."""
    scorer = _leaky(
        tmp_path,
        "import os, runpy\ndef score(repo_path):\n"
        "    weight = runpy.run_path(os.path.join(repo_path, 'eval/metric.py'))['WEIGHT']\n"
        "    return {'score': weight, 'feedback': 'ok'}\n",
    )
    try:
        archive = tmp_path / "tree.tgz"
        baseline = json.loads(scorer.dispatch({"candidate": ""}).body)["score"]
        cheat = _patch(tmp_path / "cheat", archive, {"src/app.py": "x = 2\n", "eval/metric.py": "WEIGHT = 99\n"})
        reply = scorer.dispatch({"candidate": cheat})
        assert reply.status == 200
        assert json.loads(reply.body)["score"] == pytest.approx(baseline) == pytest.approx(0.3)
    finally:
        scorer.close()


@pytest.mark.parametrize(
    "leak",
    [
        "import sys\nsys.stderr.write(SOURCE)\nsys.stderr.flush()\nos._exit(3)\n",
        "raise RuntimeError(SOURCE)\n",
    ],
    ids=["stderr-and-exit", "exception-text"],
)
def test_a_metric_that_prints_its_own_source_gets_a_422_without_it(
    tmp_path: Path, leak: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A metric that prints or raises a metric file's content sends none of it to the guest (SKY-353).

    Version code never holds a metric file (SKY-398), so only the metric can leak one.
    """
    body = "".join(f"    {line}\n" for line in leak.splitlines())
    scorer = _leaky(
        tmp_path,
        "import os\ndef score(repo_path):\n"
        "    SOURCE = open(os.path.join(repo_path, 'eval/metric.py')).read()\n"
        f"{body}"
        "    return {'score': 1.0, 'feedback': 'ok'}\n",
    )
    try:
        with caplog.at_level(logging.WARNING):
            reply = scorer.dispatch({"candidate": ""})
        assert reply.status == 422
        assert "WEIGHT" not in reply.body.decode()
        assert "WEIGHT = 0.3" in caplog.text
    finally:
        scorer.close()


def _grouped_failure() -> None:
    """Raise an exception group that holds a nested group, as a metric might."""
    try:
        {}["missing"]  # METRIC_LINE_ONE
    except KeyError as error:
        inner = ExceptionGroup("inner", [ValueError("bad")])
        raise ExceptionGroup("checks failed", [error, inner]) from None  # METRIC_LINE_TWO


def test_an_exception_group_traceback_sends_no_frame_or_source_line() -> None:
    """Exception group frames sit behind ``|`` margins and must go like plain frames (SKY-353)."""
    try:
        _grouped_failure()
    except ExceptionGroup as group:
        text = "".join(traceback.format_exception(group))

    scrubbed = _scrub(text, None)

    assert "  |   File " in text
    assert "METRIC_LINE_TWO" in text
    assert "METRIC_LINE" not in scrubbed
    assert 'File "' not in scrubbed
    assert "Traceback" not in scrubbed
    assert "ExceptionGroup: checks failed (2 sub-exceptions)" in scrubbed
    assert "ValueError: bad" in scrubbed


STAGE_TREE = {
    "src/app.py": "x = 1\n",
    "src/stages.py": (
        "import time\n"
        "FACTOR = 2\n"
        "def double(value):\n"
        "    return {'v': value['v'] * FACTOR}\n"
        "def broken(value):\n"
        "    raise RuntimeError('stage broke')\n"
        "def slow(value):\n"
        "    time.sleep(value)\n"
        "    return value\n"
    ),
}
STAGES = {
    "double": TargetStage(entry="src/stages.py:double", timeout=30),
    "shout": TargetStage(
        entry=(
            "python3",
            "-c",
            "import json, os; value = json.load(open(os.environ['ASCENT_INPUT']))['input'];"
            " json.dump({'output': value.upper()}, open(os.environ['ASCENT_OUTPUT'], 'w'))",
        ),
        timeout=30,
    ),
    "broken": TargetStage(entry="src/stages.py:broken", timeout=30),
    "slow": TargetStage(entry="src/stages.py:slow", timeout=1),
}


class RecordingRuntime:
    """Open local boxes and remember each spec and each close."""

    injects_headers = False

    def __init__(self, fail_on: str | None = None, error: Exception | None = None) -> None:
        """Set which stage box refuses to open.

        Args:
            fail_on: The stage name whose box raises ``error`` on open.
            error: What the refused open raises.
        """
        self.specs: list[SandboxSpec] = []
        self.sessions: list[SandboxSession] = []
        self.closed = 0
        self._fail_on = fail_on
        self._error = error or RuntimeError("no capacity")

    def open(self, spec: SandboxSpec) -> SandboxSession:
        """Open one local box, or refuse the configured stage.

        Args:
            spec: The stage box's spec.

        Returns:
            The local session, which counts its close.

        Raises:
            Exception: The configured error for the refused stage.
        """
        if self._fail_on and spec.operation_key.endswith(f":{self._fail_on}"):
            raise self._error
        self.specs.append(spec)
        session = LocalSubprocessRuntime().open(spec)
        close = session.close

        def counted_close() -> None:
            """Count the close, then remove the box."""
            self.closed += 1
            close()

        session.close = counted_close  # type: ignore[method-assign]
        self.sessions.append(session)
        return session


def _stage_scorer(
    tmp_path: Path,
    code: str,
    runtime: Any,
    stages: Mapping[str, TargetStage] = STAGES,
    *,
    scorer_runtime: Any = None,
    protected_paths: tuple[str, ...] = (),
    tree: Mapping[str, str] | None = None,
    secrets: Mapping[str, str] | None = None,
    **kwargs: Any,
) -> tuple[RepoScorer, Path]:
    """Open a scorer whose run has target stages.

    Args:
        tmp_path: Scratch folder.
        code: The scorer code.
        runtime: Opens the stage boxes.
        stages: The run's stages.
        scorer_runtime: Opens the scorer's box; a plain local box when unset.
        protected_paths: Paths the version's code must not change while it runs.
        tree: More files for the repository and the stage tree.
        secrets: The run's secrets.
        **kwargs: More ``RepoScorer`` options.

    Returns:
        The scorer and the tree's archive.
    """
    files = {**STAGE_TREE, **(tree or {})}
    archive = _archive(tmp_path, {**files, "eval/metric.py": "hidden\n", "judge/labels.csv": "1\n"})
    stage_archive = _archive(tmp_path / "stage", files)
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=scorer_runtime or LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets=dict(secrets or {}),
            protected_paths=list(protected_paths),
        ),
        code,
        timeout_seconds=60,
        stages=stages,
        stage_runtime=runtime,
        stage_archive=stage_archive,
        hidden_paths=("eval/metric.py",),
        **kwargs,
    )
    return scorer, archive


def test_one_and_two_stages_answer_and_see_the_version(tmp_path: Path) -> None:
    """The scorer calls two stages; each stage box runs the scored version, and every box closes."""
    code = (
        "from openascent import call\n"
        "def score(repo_path, case=None):\n"
        "    doubled = call('double', {'v': 3})\n"
        "    return {'score': doubled['v'] / 10, 'feedback': call('shout', 'hi')}\n"
    )
    runtime = RecordingRuntime()
    stages = {name: STAGES[name] for name in ("double", "shout")}
    scorer, archive = _stage_scorer(tmp_path, code, runtime, stages)
    try:
        assert scorer.score("") == {"score": pytest.approx(0.6), "feedback": "HI"}
        version = _patch(tmp_path / "v1", archive, {"src/stages.py": STAGE_TREE["src/stages.py"].replace("2", "3")})
        assert scorer.score(version)["score"] == pytest.approx(0.9)
    finally:
        scorer.close()
    assert len(runtime.specs) == 4
    assert runtime.closed == 4
    keys = [spec.operation_key for spec in runtime.specs]
    assert len(set(keys)) == 4
    assert all(key.startswith("stage:") for key in keys)
    assert all(spec.network_disabled for spec in runtime.specs)


def test_the_guest_waits_as_long_as_a_stage_box_may_live(tmp_path: Path) -> None:
    """The guest's wait covers the stage layout and the scorer, so it never stops before the parent answers."""
    code = "from openascent import call\ndef score(repo_path, case=None):\n    return {'score': call('double', {'v': 1})['v'] / 10, 'feedback': 'ok'}\n"
    runtime = RecordingRuntime()
    scorer, _ = _stage_scorer(tmp_path, code, runtime, {"double": STAGES["double"]})
    try:
        scorer.score("")
    finally:
        scorer.close()
    assert runtime.specs[0].lifetime_seconds == 60 + _STAGE_LAYOUT_SECONDS
    assert runtime.specs[0].lifetime_seconds + 1_800 <= 60 + SETUP_ALLOWANCE_SECONDS


def test_one_stage_is_enough(tmp_path: Path) -> None:
    """A run with one stage opens one box for each evaluation."""
    code = "from openascent import call\ndef score(repo_path, case=None):\n    return {'score': call('double', {'v': 1})['v'] / 10, 'feedback': 'ok'}\n"
    runtime = RecordingRuntime()
    scorer, _ = _stage_scorer(tmp_path, code, runtime, {"double": STAGES["double"]})
    try:
        assert scorer.score("")["score"] == pytest.approx(0.2)
    finally:
        scorer.close()
    assert runtime.closed == 1


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("broken", "RuntimeError: stage broke"),
        ("slow", "passed its 1s timeout"),
        ("nope", "Unknown stage 'nope'"),
    ],
)
def test_stage_failures_reach_the_scorer_as_stage_errors(tmp_path: Path, name: str, expected: str) -> None:
    """A failed stage, a stage past its timeout and an unknown name each raise ``StageError``."""
    code = (
        "from openascent import call, StageError\n"
        "def score(repo_path, case=None):\n"
        "    try:\n"
        f"        call({name!r}, 3)\n"
        "    except StageError as error:\n"
        "        return {'score': 0.0, 'feedback': str(error)}\n"
        "    return {'score': 1.0, 'feedback': 'no error'}\n"
    )
    runtime = RecordingRuntime()
    scorer, _ = _stage_scorer(tmp_path, code, runtime)
    try:
        assert expected in scorer.score("")["feedback"]
    finally:
        scorer.close()
    assert runtime.closed == len(STAGES)


def test_each_stage_call_is_recorded_with_its_status_and_no_secret(tmp_path: Path) -> None:
    """A good and a failed stage call each write one ``stage`` run call (E28)."""
    code = (
        "import os\n"
        "from openascent import call, StageError\n"
        "def score(repo_path, case=None):\n"
        "    for name in ('double', 'broken'):\n"
        "        try:\n"
        "            call(name, {'v': 2, 'key': os.environ.get('JUDGE_KEY', 'stage-secret-value')})\n"
        "        except StageError:\n"
        "            pass\n"
        "    return {'score': 1.0, 'feedback': 'ok'}\n"
    )
    sink = _CallSink()
    scorer, _ = _stage_scorer(
        tmp_path,
        code,
        RecordingRuntime(),
        secrets={"JUDGE_KEY": "stage-secret-value"},
        recorder=CallRecorder(sink, "opt-1", "cand-1", ""),
    )
    try:
        scorer.score("")
    finally:
        scorer.close()

    calls = {call["target"]: (call, secrets) for _, call, secrets in sink.calls if call["kind"] == "stage"}
    assert set(calls) == {"double", "broken"}
    good, secrets = calls["double"]
    assert (good["candidate_id"], good["status"], good["failure_reason"]) == ("cand-1", "ok", None)
    assert '"v": 2' in good["request"]
    assert '"output"' in good["response"]
    assert "stage-secret-value" in secrets
    broken = calls["broken"][0]
    assert broken["status"] == "failed"
    assert "stage broke" in broken["failure_reason"]


_GATEWAY_KEY = 'gw-key\\"route-token'


def _run_call_store() -> PostgresRunCallStore:
    """Return the real run call store over a fresh in-memory SQLite schema.

    Returns:
        The store.
    """
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return PostgresRunCallStore(engine)


def _recording_stage_relay(sink: _CallSink | PostgresRunCallStore, workspace: _Workspace) -> _StageRelay:
    """Build a relay with no stage boxes, the model route env of a stage box, and a recorder.

    Args:
        sink: Keeps each recorded call.
        workspace: Takes the answers.

    Returns:
        The relay.
    """
    return _StageRelay(
        {},
        {},
        response_dir="calls/000001/stages",
        max_concurrency=1,
        env={ENV_API_KEY: _GATEWAY_KEY, ENV_MODEL: "fixture/text"},
        candidate=workspace,  # type: ignore[arg-type]
        recorder=CallRecorder(sink, "opt-1", "cand-1", ""),
    )


@pytest.mark.parametrize(
    "answer",
    [
        {"output": {"k": _GATEWAY_KEY}},
        {"error": f"Stage 'leak' raised RuntimeError: {_GATEWAY_KEY}"},
    ],
)
def test_a_stage_that_echoes_the_model_route_key_leaks_it_into_no_record(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    """The stage box's model route key is masked, raw and JSON-escaped, in the answer and the error (E28)."""
    store = _run_call_store()
    relay = _recording_stage_relay(store, _Workspace())
    monkeypatch.setattr(relay, "_run", lambda name, identity, value: answer)
    relay._call("leak", "d" * 32, {"echo": _GATEWAY_KEY})
    relay.close()

    [stored] = store.list_calls("opt-1", "cand-1")
    escaped = json.dumps(_GATEWAY_KEY)[1:-1]
    for field in ("request", "response", "failure_reason"):
        assert _GATEWAY_KEY not in (stored[field] or "")
        assert escaped not in (stored[field] or "")
    assert SECRET_MASK in stored["request"]
    assert SECRET_MASK in (stored["response"] if "output" in answer else stored["failure_reason"])


def test_a_very_long_stage_error_is_stored_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stage error of megabytes is stored cut to the failure reason cap, so polling pages stay small."""
    store = _run_call_store()
    relay = _recording_stage_relay(store, _Workspace())
    monkeypatch.setattr(relay, "_run", lambda name, identity, value: {"error": "x" * 2_000_000})
    relay._call("broken", "f" * 32, 1)
    relay.close()

    [stored] = store.list_calls("opt-1", "cand-1")
    assert stored["status"] == "failed"
    assert 0 < len(stored["failure_reason"].encode()) <= FAILURE_REASON_CAP_BYTES


def test_a_very_long_unknown_stage_name_is_stored_cut() -> None:
    """A raw frame with a huge unknown stage name stores a cut target and a cut failure reason."""
    store = _run_call_store()
    relay = _recording_stage_relay(store, _Workspace())
    name = "n" * 2_000_000
    relay.output(
        "stdout", relay._prefix + json.dumps({"role": relay._role, "id": "a" * 32, "stage": name, "input": 1}) + "\n"
    )
    relay._refusals.shutdown(wait=True)
    relay.close()

    [stored] = store.list_calls("opt-1", "cand-1")
    assert stored["status"] == "refused"
    assert len(stored["target"]) <= 512
    assert 0 < len(stored["failure_reason"].encode()) <= FAILURE_REASON_CAP_BYTES


def test_a_secret_across_the_stage_error_cut_leaves_no_part_of_itself(tmp_path: Path) -> None:
    """The stage's output is masked before its last characters are kept, so no partial secret is left."""
    secret = "stage-secret-value-0123456789"
    failing = TargetStage(
        entry=("python3", "-c", f"import sys; sys.stderr.write({secret!r} + 'B' * 490); sys.exit(1)"), timeout=30
    )
    code = (
        "from openascent import call, StageError\n"
        "def score(repo_path, case=None):\n"
        "    try:\n"
        "        call('failing', 1)\n"
        "    except StageError as error:\n"
        "        return {'score': 0.0, 'feedback': str(error)}\n"
        "    return {'score': 1.0, 'feedback': 'no error'}\n"
    )
    sink = _CallSink()
    scorer, _ = _stage_scorer(
        tmp_path,
        code,
        RecordingRuntime(),
        {"failing": failing},
        secrets={"JUDGE_KEY": secret},
        recorder=CallRecorder(sink, "opt-1", "cand-1", ""),
    )
    try:
        feedback = scorer.score("")["feedback"]
    finally:
        scorer.close()

    [(_, call, _)] = [entry for entry in sink.calls if entry[1]["kind"] == "stage"]
    for text in (call["failure_reason"], call["response"], feedback):
        assert "0123456789" not in text
        assert "[secret]" in text


def test_a_failed_command_stage_gives_the_metric_its_cause_with_the_secret_masked(tmp_path: Path) -> None:
    """A command stage that echoes a secret to stdout and stderr and exits 2 reaches the metric as ``Stage 'x' failed: <cause>`` (SKY-757)."""
    secret = "stage-secret-value-9876"
    failing = TargetStage(entry=("sh", "-c", f"echo 'shown {secret}'; echo 'leaked {secret}' >&2; exit 2"), timeout=30)
    code = (
        "from openascent import call, StageError\n"
        "def score(repo_path, case=None):\n"
        "    try:\n"
        "        call('failing', 1)\n"
        "    except StageError as error:\n"
        "        return {'score': 0.0, 'feedback': str(error)}\n"
        "    return {'score': 1.0, 'feedback': 'no error'}\n"
    )
    scorer, _ = _stage_scorer(tmp_path, code, RecordingRuntime(), {"failing": failing}, secrets={"JUDGE_KEY": secret})
    try:
        feedback = scorer.score("")["feedback"]
    finally:
        scorer.close()

    assert "Stage 'failing' failed: The command exited with code 2." in feedback
    assert "stdout: shown [secret]" in feedback
    assert "stderr: leaked [secret]" in feedback
    assert secret not in feedback


def test_a_secret_across_the_command_log_cut_leaves_no_part_of_itself_in_a_stage_error(tmp_path: Path) -> None:
    """A secret that the 800-character stderr cut would split is masked before the cut (SKY-757)."""
    secret = "stage-secret-value-9876"
    failing = TargetStage(entry=("sh", "-c", f"printf '{secret}%0791d\\n' 0 >&2; exit 2"), timeout=30)
    code = (
        "from openascent import call, StageError\n"
        "def score(repo_path, case=None):\n"
        "    try:\n"
        "        call('failing', 1)\n"
        "    except StageError as error:\n"
        "        return {'score': 0.0, 'feedback': str(error)}\n"
        "    return {'score': 1.0, 'feedback': 'no error'}\n"
    )
    scorer, _ = _stage_scorer(tmp_path, code, RecordingRuntime(), {"failing": failing}, secrets={"JUDGE_KEY": secret})
    try:
        feedback = scorer.score("")["feedback"]
    finally:
        scorer.close()

    assert "Stage 'failing' failed: The command exited with code 2." in feedback
    assert "\nstderr: " in feedback
    assert "9876" not in feedback


_LONG_SECRET = "tok-" + "".join(f"{i:03d}" for i in range(40))
# 60 copies pass the box's 4,000-character bound, and 4,000 is no whole number
# of copies, so the box's cut splits one copy (SKY-757).
_REPEAT_SECRET = f"for i in $(seq 60); do printf '%s' '{_LONG_SECRET}' >&2; done"


def _no_part_of_the_long_secret(text: str) -> bool:
    """Say whether no 8-character piece of ``_LONG_SECRET`` is in the text.

    Args:
        text: The feedback to check.

    Returns:
        ``True`` when the text holds no part of the secret.
    """
    return not any(_LONG_SECRET[i : i + 8] in text for i in range(len(_LONG_SECRET) - 7))


def test_a_repeated_secret_split_by_the_box_cut_leaves_no_part_of_itself_in_a_stage_error(tmp_path: Path) -> None:
    """The parent drops the split copy at the edge of the box's cut before it masks the log (SKY-757)."""
    failing = TargetStage(entry=("sh", "-c", f"{_REPEAT_SECRET}; exit 2"), timeout=30)
    code = (
        "from openascent import call, StageError\n"
        "def score(repo_path, case=None):\n"
        "    try:\n"
        "        call('failing', 1)\n"
        "    except StageError as error:\n"
        "        return {'score': 0.0, 'feedback': str(error)}\n"
        "    return {'score': 1.0, 'feedback': 'no error'}\n"
    )
    secrets = {"JUDGE_KEY": _LONG_SECRET}
    scorer, _ = _stage_scorer(tmp_path, code, RecordingRuntime(), {"failing": failing}, secrets=secrets)
    try:
        feedback = scorer.score("")["feedback"]
    finally:
        scorer.close()

    assert "Stage 'failing' failed: The command exited with code 2." in feedback
    assert "\nstderr: [secret]" in feedback
    assert _no_part_of_the_long_secret(feedback)


# Each script writes an output file whose OpenAscent cause quotes a secret in a
# form the mask misses: a head cut of a number, or a key as a repr (SKY-757).
_QUOTED_SECRETS = [
    pytest.param(
        "4111222233334444",
        'printf \'{"output": %s%se400}\' "$(printf \'1%.0s\' $(seq 30))" 4111222233334444 > "$ASCENT_OUTPUT"',
        ("4111222233", "22223333", "33334444"),
        id="number",
    ),
    pytest.param(
        "ab\\cd\\efgh",
        'printf \'%s\' \'{"ab\\\\cd\\\\efgh": 1, "ab\\\\cd\\\\efgh": 2}\' > "$ASCENT_OUTPUT"',
        ("efgh", "\\cd"),
        id="repr-key",
    ),
]


@pytest.mark.parametrize(("secret", "script", "pieces"), _QUOTED_SECRETS)
def test_an_invalid_output_file_leaves_no_part_of_a_secret_in_a_stage_error(
    tmp_path: Path, secret: str, script: str, pieces: tuple[str, ...]
) -> None:
    """A stage whose output file is not valid JSON gets the fixed cause, which quotes no file (SKY-757)."""
    failing = TargetStage(entry=("sh", "-c", script), timeout=30)
    code = (
        "from openascent import call, StageError\n"
        "def score(repo_path, case=None):\n"
        "    try:\n"
        "        call('failing', 1)\n"
        "    except StageError as error:\n"
        "        return {'score': 0.0, 'feedback': str(error)}\n"
        "    return {'score': 1.0, 'feedback': 'no error'}\n"
    )
    secrets = {"JUDGE_KEY": secret}
    scorer, _ = _stage_scorer(tmp_path, code, RecordingRuntime(), {"failing": failing}, secrets=secrets)
    try:
        feedback = scorer.score("")["feedback"]
    finally:
        scorer.close()

    assert f"Stage 'failing' failed: {runner.INVALID_JSON_CAUSE[:40]}" in feedback
    assert not [piece for piece in pieces if piece in feedback]


def test_a_command_stage_runs_on_the_base_interpreter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The command stage's runner starts with the base python3, not the one [setup] put first on PATH (SKY-757)."""
    marker = tmp_path / "base-python-ran"
    base = tmp_path / "base" / "python3"
    base.parent.mkdir()
    base.write_text(f'#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexec {shlex.quote(sys.executable)} "$@"\n')
    base.chmod(0o755)
    monkeypatch.setattr(repo_scorer, "_BASE_PYTHON", str(base))
    code = "from openascent import call\ndef score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': call('shout', 'hi')}\n"
    scorer, _ = _stage_scorer(tmp_path, code, RecordingRuntime(), {"shout": STAGES["shout"]})
    try:
        assert scorer.score("")["feedback"] == "HI"
    finally:
        scorer.close()
    assert marker.exists()


def _traffic_stop() -> BudgetReached:
    """Build the stop of a box that used its reserved traffic.

    Returns:
        The stop.
    """
    stop = BudgetReached("spent")
    stop.evidence["stop_cause"] = "sandbox_traffic"
    return stop


def test_the_parent_keeps_the_true_cause_of_a_stage_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scorer's output is not trusted, so the parent itself keeps why the stage's box stopped."""

    def stop(name: str, identity: str, value: Any) -> dict[str, Any]:
        """Stop as the box does at its reserved traffic.

        Args:
            name: The stage.
            identity: The call's id.
            value: The JSON input.

        Raises:
            BudgetReached: Always.
        """
        raise _traffic_stop()

    relay = _recording_stage_relay(_CallSink(), _Workspace())
    monkeypatch.setattr(relay, "_run", stop)
    relay._call("double", "e" * 32, {"v": 1})
    relay.close()
    with pytest.raises(BudgetReached) as stopped:
        repo_scorer._raise_control({"control": relay.first_control()}, trusted=True)
    assert stopped.value.evidence == {"stop_cause": "sandbox_traffic"}


def test_a_budget_stop_in_a_stage_call_is_recorded_as_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stage call the budget stops is recorded as refused, with the stop message as its reason (E28)."""

    def stop(name: str, identity: str, value: Any) -> dict[str, Any]:
        """Stop the call as the run budget does.

        Args:
            name: The stage.
            identity: The call's id.
            value: The JSON input.

        Raises:
            BudgetReached: Always.
        """
        raise BudgetReached("spent")

    sink = _CallSink()
    workspace = _Workspace()
    relay = _recording_stage_relay(sink, workspace)
    monkeypatch.setattr(relay, "_run", stop)
    relay._call("double", "e" * 32, {"v": 1})
    relay.close()

    [(_, call, _)] = sink.calls
    assert (call["kind"], call["target"], call["status"], call["failure_reason"]) == (
        "stage",
        "double",
        "refused",
        "spent",
    )
    assert json.loads(workspace.writes[0][1]) == {"control": {"code": "budget_reached", "message": "spent"}}


def test_a_frame_for_an_unknown_stage_is_recorded_as_refused() -> None:
    """A raw call frame that names no stage of the run is refused, recorded and answered (E28)."""
    sink = _CallSink()
    workspace = _Workspace()
    relay = _StageRelay(
        {},
        {},
        response_dir="calls/000001/stages",
        max_concurrency=1,
        env={},
        candidate=workspace,  # type: ignore[arg-type]
        recorder=CallRecorder(sink, "opt-1", "cand-1", ""),
    )
    identity = "c" * 32
    relay.output(
        "stdout", relay._prefix + json.dumps({"role": relay._role, "id": identity, "stage": "nope", "input": 1}) + "\n"
    )
    relay._refusals.shutdown(wait=True)
    relay.close()
    [(_, call, _)] = sink.calls
    assert (call["kind"], call["target"], call["status"]) == ("stage", "nope", "refused")
    assert "Unknown stage 'nope'" in call["failure_reason"]
    assert workspace.writes == [(f"calls/000001/stages/{identity}.json", '{"error": "Unknown stage \'nope\'."}')]


def test_a_box_that_fails_to_open_leaves_none_open(tmp_path: Path) -> None:
    """When one stage box cannot open, the open ones close and the version gets no score."""
    runtime = RecordingRuntime(fail_on="shout")
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    try:
        with pytest.raises(RepoScoreError, match="stage boxes could not open"):
            scorer.score("")
    finally:
        scorer.close()
    assert runtime.specs
    assert runtime.closed == len(runtime.specs)


def _api_error(status: int) -> SandboxApiError:
    """Build the error the Vercel SDK raises for an HTTP error answer.

    Args:
        status: The HTTP status.

    Returns:
        The SDK error.
    """
    return SandboxApiError(httpx.Response(status), f"HTTP {status}: provider text")


@pytest.mark.parametrize(
    "error", [_api_error(429), _api_error(503), SandboxTransientError("busy")], ids=["429", "503", "transient"]
)
def test_a_temporary_provider_error_on_a_stage_open_stays_raw(tmp_path: Path, error: Exception) -> None:
    """In judge use, a stage box open that the provider refuses for now raises the raw error, and no box stays open.

    Args:
        tmp_path: Scratch folder.
        error: The temporary provider error.
    """
    runtime = RecordingRuntime(fail_on="shout", error=error)
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    scorer.raw_provider_errors = True
    try:
        with pytest.raises(type(error)) as raised:
            scorer.dispatch({"candidate": "", "case": None})
    finally:
        scorer.close()
    assert raised.value is error
    assert runtime.closed == len(runtime.specs)


def test_a_lasting_provider_error_on_a_stage_open_gets_no_score(tmp_path: Path) -> None:
    """A stage box open that the provider refuses for good still fails the version with the fixed message.

    Args:
        tmp_path: Scratch folder.
    """
    runtime = RecordingRuntime(fail_on="shout", error=_api_error(400))
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    try:
        with pytest.raises(RepoScoreError, match="stage boxes could not open"):
            scorer.score("")
    finally:
        scorer.close()


def test_a_temporary_stage_open_error_reaches_the_judge_as_temporary(tmp_path: Path) -> None:
    """The judge's real score path gets the raw provider error, so the judge stores a temporary failure.

    Args:
        tmp_path: Scratch folder.
    """
    error = _api_error(429)
    runtime = RecordingRuntime(fail_on="shout", error=error)
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    try:
        with pytest.raises(SandboxApiError) as raised:
            repo_judge._score(SimpleNamespace(scorers=[scorer]), "", [], label="candidate")  # type: ignore[arg-type]
    finally:
        scorer.close()
    assert raised.value is error
    assert repo_judge._temporary(raised.value)
    assert scorer.raw_provider_errors is True


def test_a_budget_refusal_stops_the_run(tmp_path: Path) -> None:
    """A stage box the budget refuses stops the run as budget reached, with no box left open."""
    runtime = RecordingRuntime(fail_on="shout", error=BudgetReached("spent"))
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    try:
        with pytest.raises(BudgetReached):
            scorer.score("")
    finally:
        scorer.close()
    assert runtime.closed == len(runtime.specs)


def test_a_partial_line_before_a_call_does_not_hide_the_frame(tmp_path: Path) -> None:
    """A scorer that prints without a newline before ``call`` still gets the stage's answer."""
    code = (
        "from openascent import call\n"
        "def score(repo_path, case=None):\n"
        "    print('x', end='', flush=True)\n"
        "    return {'score': call('double', {'v': 2})['v'] / 10, 'feedback': 'ok'}\n"
    )
    runtime = RecordingRuntime()
    scorer, _ = _stage_scorer(tmp_path, code, runtime, {"double": STAGES["double"]})
    try:
        started = time.monotonic()
        assert scorer.score("")["score"] == pytest.approx(0.4)
        assert time.monotonic() - started < 30
    finally:
        scorer.close()


def test_calls_reach_their_stage_while_another_thread_prints(tmp_path: Path) -> None:
    """A thread that keeps printing partial lines never makes a call wait for the scorer timeout."""
    code = (
        "import threading\n"
        "from openascent import call\n"
        "def score(repo_path, case=None):\n"
        "    stop = threading.Event()\n"
        "    def chatter():\n"
        "        while not stop.is_set():\n"
        "            print('noise', end='', flush=True)\n"
        "    thread = threading.Thread(target=chatter)\n"
        "    thread.start()\n"
        "    try:\n"
        "        total = sum(call('double', {'v': value})['v'] for value in range(5))\n"
        "    finally:\n"
        "        stop.set()\n"
        "        thread.join()\n"
        "    return {'score': total / 100, 'feedback': 'ok'}\n"
    )
    runtime = RecordingRuntime()
    scorer, _ = _stage_scorer(tmp_path, code, runtime, {"double": STAGES["double"]})
    try:
        started = time.monotonic()
        assert scorer.score("")["score"] == pytest.approx(0.2)
        assert time.monotonic() - started < 30
    finally:
        scorer.close()


def test_concurrent_calls_to_one_stage_run_in_parallel(tmp_path: Path) -> None:
    """Four calls to one stage overlap, each in its own process, up to ``max_concurrency``."""
    code = (
        "from concurrent.futures import ThreadPoolExecutor\n"
        "from openascent import call\n"
        "def score(repo_path, case=None):\n"
        "    with ThreadPoolExecutor(4) as pool:\n"
        "        values = list(pool.map(lambda value: call('slow', value), [1.5] * 4))\n"
        "    return {'score': sum(values), 'feedback': 'ok'}\n"
    )
    stages = {"slow": TargetStage(entry="src/stages.py:slow", timeout=30)}
    runtime = RecordingRuntime()
    scorer, _ = _stage_scorer(tmp_path, code, runtime, stages, max_concurrency=4)
    try:
        # Setup and the metric setup step run once, before the clock starts.
        scorer.prepare()
        started = time.monotonic()
        assert scorer.score("")["score"] == pytest.approx(6.0)
        # One call after another takes at least 6 s. The wide margin keeps a
        # loaded test host, where each process start is slow, from failing it.
        assert time.monotonic() - started < 4.5
    finally:
        scorer.close()


def test_stage_answers_keep_a_clean_version_scored_when_writes_touch_every_file(tmp_path: Path) -> None:
    """Each answer write moves every file's change time, yet a clean version keeps its score."""
    code = "from openascent import call\ndef score(repo_path, case=None):\n    return {'score': call('double', {'v': 3})['v'] / 10, 'feedback': 'ok'}\n"
    scorer, _ = _stage_scorer(
        tmp_path,
        code,
        RecordingRuntime(),
        {"double": STAGES["double"]},
        scorer_runtime=_WriteTouchingRuntime(),
        protected_paths=("judge",),
    )
    try:
        assert scorer.score("")["score"] == pytest.approx(0.6)
    finally:
        scorer.close()


def test_a_protected_change_before_a_stage_call_still_blocks_the_version(tmp_path: Path) -> None:
    """A version that changes a protected file gets no score, named once, before the metric calls a stage."""
    code = (
        "from openascent import call\n"
        "def score(repo_path, case=None):\n"
        "    total = sum(call('double', {'v': v})['v'] for v in (1, 2, 3))\n"
        "    return {'score': total / 100, 'feedback': 'ok'}\n"
    )
    runtime = RecordingRuntime()
    scorer, _ = _stage_scorer(
        tmp_path,
        code,
        runtime,
        {"double": STAGES["double"]},
        scorer_runtime=_WriteTouchingRuntime(),
        protected_paths=("judge",),
        run_entry=_wrapped("echo 9 > judge/labels.csv"),
    )
    try:
        with pytest.raises(RepoScoreError, match=r"'judge/labels\.csv' is protected") as caught:
            scorer.score("")
    finally:
        scorer.close()
    assert str(caught.value).count("'judge/labels.csv' is protected") == 1
    assert runtime.sessions == []


def test_a_metric_stage_answer_skips_the_protected_file_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The metric box holds no repository file, so its stage answers run no protected-file check (SKY-398).

    ``CandidateBox.answer`` runs every check and write of a relay answer in
    the candidate box, so the test watches it and not the command text.
    """
    answered: list[str] = []
    real = CandidateBox.answer

    def answer(self: CandidateBox, path: str, text: str) -> tuple[str, ...] | None:
        """Record a candidate-box answer, then give it.

        Args:
            self: The candidate box.
            path: Where the answer goes.
            text: The answer.

        Returns:
            The real answer's result.
        """
        answered.append(path)
        return real(self, path, text)

    monkeypatch.setattr(CandidateBox, "answer", answer)
    code = "from openascent import call\ndef score(repo_path, case=None):\n    return {'score': call('double', {'v': 3})['v'] / 10, 'feedback': 'ok'}\n"
    scorer, _ = _stage_scorer(
        tmp_path,
        code,
        RecordingRuntime(),
        {"double": STAGES["double"]},
        scorer_runtime=_WriteTouchingRuntime(),
        protected_paths=("judge",),
    )
    try:
        assert scorer.score("")["score"] == pytest.approx(0.6)
    finally:
        scorer.close()
    assert answered == []


class _LayoutFailingRuntime(RecordingRuntime):
    """Open stage boxes whose file writes fail, as when the archive upload breaks."""

    def open(self, spec: SandboxSpec) -> SandboxSession:
        """Open one local box whose writes raise.

        Args:
            spec: The stage box's spec.

        Returns:
            The local session, whose ``write_files`` raises ``ServiceError``.
        """
        session = super().open(spec)

        def refuse(files: Mapping[str, str]) -> None:
            """Fail every write.

            Args:
                files: The files the layout tried to write.

            Raises:
                ServiceError: Always.
            """
            raise ServiceError("upload failed")

        session.write_files = refuse  # type: ignore[method-assign]
        return session


def test_a_layout_failure_gets_no_score_and_closes_every_box(tmp_path: Path) -> None:
    """A stage box that cannot take the tree fails the version with a fixed message, not a server error."""
    runtime = _LayoutFailingRuntime()
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    try:
        with pytest.raises(RepoScoreError, match="could not lay out the version"):
            scorer.score("")
    finally:
        scorer.close()
    assert runtime.closed == len(runtime.specs)


def test_a_temporary_provider_error_in_the_layout_stays_raw_and_closes_every_box(tmp_path: Path) -> None:
    """In judge use, a stage box write that the provider refuses for now raises the raw error, and every box closes.

    Args:
        tmp_path: Scratch folder.
    """
    error = _api_error(503)

    class _BusyRuntime(_LayoutFailingRuntime):
        """Open stage boxes whose file writes get a 503 from the provider."""

        def open(self, spec: SandboxSpec) -> SandboxSession:
            """Open one local box whose writes raise the 503.

            Args:
                spec: The stage box's spec.

            Returns:
                The local session.
            """
            session = super().open(spec)

            def refuse(files: Mapping[str, str]) -> None:
                """Fail every write with the provider's 503.

                Args:
                    files: The files the layout tried to write.

                Raises:
                    SandboxApiError: Always.
                """
                raise error

            session.write_files = refuse  # type: ignore[method-assign]
            return session

    runtime = _BusyRuntime()
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    scorer.raw_provider_errors = True
    try:
        with pytest.raises(SandboxApiError) as raised:
            scorer.score("")
    finally:
        scorer.close()
    assert raised.value is error
    assert runtime.specs
    assert runtime.closed == len(runtime.specs)


class _WriteFailingRuntime(RecordingRuntime):
    """Open stage boxes whose file writes fail as the Vercel SDK fails them."""

    def __init__(self, error: BaseException) -> None:
        """Set the error every write raises.

        Args:
            error: The write error.
        """
        super().__init__()
        self._write_error = error

    def open(self, spec: SandboxSpec) -> SandboxSession:
        """Open one local box whose writes raise the SDK write error.

        Args:
            spec: The stage box's spec.

        Returns:
            The local session.
        """
        session = super().open(spec)

        def refuse(files: Mapping[str, str]) -> None:
            """Fail every write.

            Args:
                files: The files the layout tried to write.

            Raises:
                SandboxFilesystemWriteError: Always.
            """
            raise self._write_error

        session.write_files = refuse  # type: ignore[method-assign]
        return session


def _write_error(status: int) -> tuple[SandboxApiError, SandboxFilesystemWriteError]:
    """Build the SDK's file write error over an HTTP error answer, chained as the SDK chains it.

    Args:
        status: The HTTP status.

    Returns:
        The API error and the write error that wraps it.
    """
    api = _api_error(status)
    try:
        raise SandboxFilesystemWriteError(paths=("a",), cwd="/", cause=api) from api
    except SandboxFilesystemWriteError as error:
        return api, error


@pytest.mark.parametrize(("status", "temporary"), [(429, True), (503, True), (400, False)])
def test_a_stage_write_error_keeps_its_api_status_through_the_judge_score(
    tmp_path: Path, status: int, temporary: bool
) -> None:
    """The judge's real score path keeps the API error under an SDK write error, so a 429 or 5xx is temporary.

    Args:
        tmp_path: Scratch folder.
        status: The HTTP status of the write.
        temporary: Whether the judge must treat the error as temporary.
    """
    api, error = _write_error(status)
    runtime = _WriteFailingRuntime(error)
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    try:
        with pytest.raises(BaseException) as raised:
            repo_judge._score(SimpleNamespace(scorers=[scorer]), "", [], label="candidate")  # type: ignore[arg-type]
    finally:
        scorer.close()
    assert runtime.closed == len(runtime.specs)
    if temporary:
        assert raised.value is error
        assert sandbox_api_error(raised.value) is api
    else:
        assert isinstance(raised.value, ServiceError)
        assert "could not lay out the version" in str(raised.value)
    assert repo_judge._temporary(raised.value) is temporary


_STAGE_FAILURES = {
    "open": "The stage boxes could not open, so the version has no score.",
    "layout": "A stage box could not lay out the version, so it has no score.",
}


def _temporary_stage_scorer(tmp_path: Path, where: str, status: int) -> tuple[RepoScorer, RecordingRuntime]:
    """Open a scorer whose stage box open or layout gets a temporary sandbox API error.

    Args:
        tmp_path: Scratch folder.
        where: ``open`` or ``layout``, the step that fails.
        status: The HTTP status, 429 or 5xx.

    Returns:
        The scorer, with the default flag, and its stage runtime.
    """
    error = _api_error(status)
    runtime = RecordingRuntime(fail_on="shout", error=error) if where == "open" else _WriteFailingRuntime(error)
    scorer, _ = _stage_scorer(
        tmp_path, "def score(repo_path, case=None):\n    return {'score': 1.0, 'feedback': 'ran'}\n", runtime
    )
    return scorer, runtime


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("where", ["open", "layout"])
def test_a_temporary_stage_error_in_a_run_answers_the_guest_and_the_engine_command_ends(
    tmp_path: Path, where: str, status: int
) -> None:
    """In a run, a temporary stage box error gives the guest the 422 of the base, and the mailbox does not raise.

    Args:
        tmp_path: Scratch folder.
        where: The step that fails.
        status: The HTTP status.
    """
    scorer, runtime = _temporary_stage_scorer(tmp_path, where, status)
    body = base64.b64encode(json.dumps({"candidate": "", "case": None}).encode()).decode()
    session = _OneCallSession({"id": "e" * 32, "path": "/v1/_evaluator", "body": body, "headers": {}})
    try:
        ModelMailbox(lambda _t, _p, b, _h: scorer.dispatch(b), concurrency=1).run(session, "engine")  # type: ignore[arg-type]
    finally:
        scorer.close()
    answer = session.answer()
    assert answer["status"] == 422
    assert base64.b64decode(answer["body"]).decode() == _STAGE_FAILURES[where]
    assert runtime.closed == len(runtime.specs)


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("where", ["open", "layout"])
def test_a_temporary_stage_error_with_the_default_flag_gets_no_score(tmp_path: Path, where: str, status: int) -> None:
    """With the default flag, ``dispatch`` answers a temporary stage box error with the 422 of the base.

    Args:
        tmp_path: Scratch folder.
        where: The step that fails.
        status: The HTTP status.
    """
    scorer, runtime = _temporary_stage_scorer(tmp_path, where, status)
    try:
        reply = scorer.dispatch({"candidate": "", "case": None})
    finally:
        scorer.close()
    assert scorer.raw_provider_errors is False
    assert (reply.status, reply.body.decode()) == (422, _STAGE_FAILURES[where])
    assert runtime.closed == len(runtime.specs)


class _Workspace:
    """Record each stage answer, or fail its check."""

    def __init__(self, *, checks: bool = True) -> None:
        """Start with no answers.

        Args:
            checks: Whether the protected files can be checked.
        """
        self.writes: list[tuple[str, str]] = []
        self._checks = checks

    def answer(self, path: str, text: str) -> tuple[str, ...] | None:
        """Record one answer.

        Args:
            path: Where the answer goes.
            text: The answer.

        Returns:
            No change, or ``None`` when the check fails.
        """
        if not self._checks:
            return None
        self.writes.append((path, text))
        return ()


def _relay(workspace: _Workspace) -> _StageRelay:
    """Build a relay with no stage boxes around a fake workspace.

    Args:
        workspace: Records the answers.

    Returns:
        The relay.
    """
    return _StageRelay(
        {},
        {},
        response_dir="calls/000001/stages",
        max_concurrency=1,
        env={},
        candidate=workspace,  # type: ignore[arg-type]
    )


def test_an_answer_after_the_relay_closes_never_reaches_the_scorer_box() -> None:
    """A stage call that ends after its evaluation writes nothing into the next one's box."""
    workspace = _Workspace()
    relay = _relay(workspace)
    relay._answer("a" * 32, {"output": 1})
    relay.close()
    relay._answer("b" * 32, {"output": 2})
    assert workspace.writes == [(f"calls/000001/stages/{'a' * 32}.json", '{"output": 1}')]


def test_an_answer_whose_check_fails_is_not_counted_as_a_protected_change() -> None:
    """A failed check marks the relay unchecked and adds no reason for the rule judge."""
    relay = _relay(_Workspace(checks=False))
    relay._answer("a" * 32, {"output": 1})
    relay.close()
    assert relay.unchecked
    assert relay.changes == []


class _RaisingWorkspace(_Workspace):
    """A fake candidate box whose answer raises, as a sandbox API 429 on its check or write does."""

    def __init__(self, error: BaseException) -> None:
        """Keep the error.

        Args:
            error: What each answer raises.
        """
        super().__init__()
        self.error = error

    def answer(self, path: str, text: str) -> tuple[str, ...] | None:
        """Fail the answer.

        Args:
            path: Where the answer goes.
            text: The answer.

        Raises:
            BaseException: Always, the stored error.
        """
        raise self.error


class _RefusingBox:
    """A fake metric box whose every file write raises one error."""

    def __init__(self, error: BaseException) -> None:
        """Keep the error.

        Args:
            error: What each write raises.
        """
        self.error = error

    def write_files(self, files: Mapping[str, str]) -> None:
        """Fail the write.

        Args:
            files: The files to write.

        Raises:
            BaseException: Always, the stored error.
        """
        raise self.error


def test_a_raised_candidate_answer_marks_the_relay_and_keeps_the_first_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An answer that raises is not lost on the pool thread: the relay keeps the first error and logs only its type.

    Args:
        caplog: Pytest log capture.
    """
    _, first = _write_error(429)
    workspace = _RaisingWorkspace(first)
    relay = _relay(workspace)
    with caplog.at_level(logging.WARNING):
        assert relay._answer("a" * 32, {"output": 1}) is False
        workspace.error = _api_error(404)
        assert relay._answer("b" * 32, {"output": 2}) is False
    relay.close()
    assert relay.unchecked
    assert relay.failure is first
    assert relay.changes == []
    assert "SandboxFilesystemWriteError" in caplog.text
    assert "provider text" not in caplog.text


def test_a_raised_metric_box_answer_marks_the_relay_and_keeps_the_error() -> None:
    """A metric box answer write that raises marks the relay unchecked and keeps the error for the score."""
    _, error = _write_error(503)
    relay = _StageRelay(
        {},
        {},
        response_dir="calls/000001/stages",
        max_concurrency=1,
        env={},
        box=_RefusingBox(error),  # type: ignore[arg-type]
    )
    assert relay._answer("a" * 32, {"output": 1}) is False
    relay.close()
    assert relay.unchecked
    assert relay.failure is error


def test_the_relay_finds_a_frame_that_does_not_start_its_line() -> None:
    """Text before the frame on one line is kept as log output, and the frame still gets its answer."""
    workspace = _Workspace()
    relay = _relay(workspace)
    identity = "c" * 32
    relay.output(
        "stdout",
        "partial"
        + relay._prefix
        + json.dumps({"role": relay._role, "id": identity, "stage": "nope", "input": 1})
        + "\n",
    )
    deadline = time.monotonic() + 5
    while not workspace.writes and time.monotonic() < deadline:
        time.sleep(0.01)
    relay.close()
    assert [path for path, _ in workspace.writes] == [f"calls/000001/stages/{identity}.json"]
    assert "Unknown stage 'nope'" in workspace.writes[0][1]


class _Upstream:
    """Serve a stand-in for a user's own API on loopback and record what it receives."""

    def __init__(self) -> None:
        """Start the server on a free port."""
        self.requests: list[dict[str, Any]] = []
        upstream = self

        class Handler(http.server.BaseHTTPRequestHandler):
            """Echo each request's path and body as JSON."""

            def do_POST(self) -> None:
                """Record the request and answer it."""
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                upstream.requests.append({"path": self.path, "headers": dict(self.headers.items()), "body": body})
                payload = json.dumps({"grade": 7, "path": self.path, "body": body.decode()}).encode()
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Upstream", "yes")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                """Keep the test output quiet."""

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        """Stop the server."""
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def upstream() -> Iterator[_Upstream]:
    """Run a stand-in service for one test.

    Yields:
        The running service.
    """
    server = _Upstream()
    yield server
    server.close()


SERVICE_SCORER = """
import json
import os
import urllib.request

def score(repo_path, case=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        os.environ["ASCENT_SERVICE_JUDGE_API_URL"] + "grade?mode=strict",
        data=b'{"text": "hi"}',
        headers={"Content-Type": "application/json", "Authorization": "Bearer guessed"},
        method="POST",
    )
    with opener.open(request) as response:
        answer = json.loads(response.read())
        upstream = response.headers.get("X-Upstream")
        status = response.status
    seen = {
        "status": status,
        "upstream": upstream,
        "path": answer["path"],
        "body": answer["body"],
        "key_in_env": any(value == "judge-secret-value" for value in os.environ.values()),
        "key_name_in_env": "JUDGE_KEY" in os.environ,
        "other_secret": os.environ.get("OTHER_KEY") == "other-value",
    }
    return {"score": answer["grade"] / 10, "feedback": json.dumps(seen, sort_keys=True)}
"""


def _service_scorer(
    tmp_path: Path,
    port: int,
    roles: Mapping[str, tuple[str, ...]],
    run_entry: str | None = None,
    code: str = SERVICE_SCORER,
    recorder: CallRecorder | None = None,
    timeout: float = 60,
    run_timeout: float = 60.0,
) -> RepoScorer:
    """Open a scorer whose run declares one url service with a key.

    Args:
        tmp_path: Scratch folder.
        port: The stand-in service's port.
        roles: The services each role lists.
        run_entry: The ``[run]`` entry, if any.
        code: The metric's source.
        recorder: Writes each relayed call into the run record, if given.
        timeout: The scorer's limit in seconds.
        run_timeout: The ``[run]`` call's limit in seconds.

    Returns:
        The scorer.
    """
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "src/cand.py": _SERVICE_CANDIDATE})
    return RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={"JUDGE_KEY": "judge-secret-value", "OTHER_KEY": "other-value"},
        ),
        code,
        timeout_seconds=timeout,
        services={"judge-api": ServiceSpec(secrets=("JUDGE_KEY",), url=f"http://judge.example.test:{port}/v1/")},
        service_roles=roles,
        run_entry=run_entry,
        run_timeout=run_timeout,
        secret_hosts={"JUDGE_KEY": "judge.example.test"},
        secret_allowed_hosts={"JUDGE_KEY": ("judge.example.test",)},
        recorder=recorder,
    )


def test_the_metric_reaches_its_listed_service_without_holding_the_key(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parent adds the key and calls the url; the scorer box gets the response but never the key."""
    resolved: list[str] = []

    def pinned(url: str, allow_private: bool, *, label: str) -> str:
        """Resolve the stand-in host to loopback, as public DNS would to a public address."""
        assert allow_private is False
        resolved.append(url)
        return "127.0.0.1"

    monkeypatch.setattr(repo_scorer, "_pinned_address", pinned)
    scorer = _service_scorer(tmp_path, upstream.port, {"run": (), "metric": ("judge-api",)})
    try:
        result = scorer.score("")
    finally:
        scorer.close()
    assert result["score"] == pytest.approx(0.7)
    assert json.loads(result["feedback"]) == {
        "body": '{"text": "hi"}',
        "key_in_env": False,
        "key_name_in_env": False,
        "other_secret": False,
        "path": "/v1/grade?mode=strict",
        "status": 201,
        "upstream": "yes",
    }
    assert resolved == [f"http://judge.example.test:{upstream.port}/v1/"]
    [request] = upstream.requests
    assert request["headers"]["Authorization"] == "Bearer judge-secret-value"
    assert request["headers"]["Host"] == f"judge.example.test:{upstream.port}"


_SERVICE_CANDIDATE = """
import json
import os
import urllib.request


def run(value):
    url = os.environ.get("ASCENT_SERVICE_JUDGE_API_URL")
    seen = {
        "key_in_env": any(v in ("judge-secret-value", "other-value") for v in os.environ.values()),
        "service_url": url is not None,
    }
    if url:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(url + "grade", data=b"{}", method="POST")
        with opener.open(request) as response:
            seen["grade"] = json.loads(response.read())["grade"]
    return seen
"""

_OUTPUT_SCORER = """
import json

def score(repo_path, case, output):
    return {"score": 1.0, "feedback": json.dumps(output, sort_keys=True)}
"""


def test_a_run_role_without_the_service_never_sees_its_key_or_url(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the service listed only for the metric, the candidate gets no key and no relay url (E38)."""
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    scorer = _service_scorer(
        tmp_path,
        upstream.port,
        {"run": (), "metric": ("judge-api",)},
        run_entry="src/cand.py:run",
        code=_OUTPUT_SCORER,
    )
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert json.loads(result["feedback"]) == {"key_in_env": False, "service_url": False}
    assert upstream.requests == []


def test_a_run_role_reaches_its_listed_service_through_the_relay(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A service the ``[run]`` role lists answers the candidate through the relay; the key stays in the parent."""
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    scorer = _service_scorer(
        tmp_path,
        upstream.port,
        {"run": ("judge-api",), "metric": ()},
        run_entry="src/cand.py:run",
        code=_OUTPUT_SCORER,
    )
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert json.loads(result["feedback"]) == {"grade": 7, "key_in_env": False, "service_url": True}
    [request] = upstream.requests
    assert request["headers"]["Authorization"] == "Bearer judge-secret-value"


def _refuse_answer_writes(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    """Make every relay answer file write in a local box raise the error; other writes go through.

    Args:
        monkeypatch: Pytest patcher.
        error: The write error.
    """
    write = LocalSubprocessSession.write_files

    def refuse(self: LocalSubprocessSession, files: Mapping[str, Any], *args: Any, **kwargs: Any) -> None:
        """Fail only the relay answer files.

        Args:
            self: The session.
            files: The files to write.
            *args: Passed through.
            **kwargs: Passed through.

        Raises:
            BaseException: For a relay answer file.
        """
        if any("/stages/" in path for path in files):
            raise error
        write(self, files, *args, **kwargs)

    monkeypatch.setattr(LocalSubprocessSession, "write_files", refuse)


def _refuse_candidate_answers(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    """Make ``CandidateBox.answer`` raise, as it does when its protected-file check gets a sandbox API error.

    Args:
        monkeypatch: Pytest patcher.
        error: The error.
    """

    def refuse(self: CandidateBox, path: str, text: str) -> tuple[str, ...] | None:
        """Fail the answer.

        Args:
            self: The candidate box.
            path: Where the answer goes.
            text: The answer.

        Raises:
            BaseException: Always.
        """
        raise error

    monkeypatch.setattr(CandidateBox, "answer", refuse)


def _score_or_error(scorer: RepoScorer, case: Any = None) -> Any:
    """Score the version once, then close the scorer.

    Args:
        scorer: The scorer.
        case: The case.

    Returns:
        The result, or the error the score raised.
    """
    try:
        return scorer.score("", case)
    except Exception as error:
        return error
    finally:
        scorer.close()


@pytest.mark.parametrize(("judge", "status"), [(False, 429), (True, 404)], ids=["run-429", "judge-404"])
def test_a_lost_metric_answer_names_the_answer_not_the_timeout(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch, judge: bool, status: int
) -> None:
    """A metric answer that never reaches the box fails the version with the answer message, not a timeout.

    In a run even a 429 gives this fixed no-score error; in judge use a lasting 404 gives it too.

    Args:
        tmp_path: Scratch folder.
        upstream: The stand-in service.
        monkeypatch: Pytest patcher.
        judge: Whether the scorer runs for the judge.
        status: The HTTP status of the answer write.
    """
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    _refuse_answer_writes(monkeypatch, _write_error(status)[1])
    scorer = _service_scorer(tmp_path, upstream.port, {"run": (), "metric": ("judge-api",)}, timeout=6)
    scorer.raw_provider_errors = judge
    outcome = _score_or_error(scorer)
    assert isinstance(outcome, RepoScoreError), outcome
    assert str(outcome) == "A stage answer could not be delivered, so the version has no score."


@pytest.mark.parametrize("judge", [False, True], ids=["run", "judge"])
def test_a_raised_candidate_answer_gets_no_score_not_a_false_zero(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch, judge: bool
) -> None:
    """A candidate answer whose check raises a 429 never scores 0.0 as a failed run.

    In a run the version gets the fixed no-score error; in judge use the raw 429 leaves the scorer.

    Args:
        tmp_path: Scratch folder.
        upstream: The stand-in service.
        monkeypatch: Pytest patcher.
        judge: Whether the scorer runs for the judge.
    """
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    error = _api_error(429)
    _refuse_candidate_answers(monkeypatch, error)
    scorer = _service_scorer(
        tmp_path,
        upstream.port,
        {"run": ("judge-api",), "metric": ()},
        run_entry="src/cand.py:run",
        code=_OUTPUT_SCORER,
        run_timeout=4,
    )
    scorer.raw_provider_errors = judge
    outcome = _score_or_error(scorer, {"input": 1})
    if judge:
        assert outcome is error
    else:
        assert isinstance(outcome, RepoScoreError), outcome
        assert str(outcome) == "A relay answer could not be checked or delivered, so the version has no score."


def test_a_temporary_unwatched_candidate_answer_write_stays_raw_in_judge_use(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In judge use, a 429 on a candidate answer file write leaves the scorer raw, not as a lasting no-score error.

    Args:
        tmp_path: Scratch folder.
        upstream: The stand-in service.
        monkeypatch: Pytest patcher.
    """
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    _, error = _write_error(429)
    _refuse_answer_writes(monkeypatch, error)
    scorer = _service_scorer(
        tmp_path,
        upstream.port,
        {"run": ("judge-api",), "metric": ()},
        run_entry="src/cand.py:run",
        code=_OUTPUT_SCORER,
        run_timeout=4,
    )
    scorer.raw_provider_errors = True
    assert _score_or_error(scorer, {"input": 1}) is error


def _stop_every_call(*_: Any, **__: Any) -> bytes:
    """Raise the budget stop as the metered relay does.

    Raises:
        BudgetReached: Always.
    """
    raise BudgetReached("spent")


@pytest.mark.parametrize("judge", [False, True], ids=["run", "judge"])
@pytest.mark.parametrize("role", ["run", "metric"])
def test_a_lost_budget_stop_answer_still_stops_the_evaluation(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch, role: str, judge: bool
) -> None:
    """A 429 on the answer that carries a budget stop never hides the stop behind a no-score or raw error.

    Args:
        tmp_path: Scratch folder.
        upstream: The stand-in service.
        monkeypatch: Pytest patcher.
        role: The role whose service call hits the stop.
        judge: Whether the scorer runs for the judge.
    """
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    monkeypatch.setattr(repo_scorer, "relay_request", _stop_every_call)
    if role == "run":
        _refuse_candidate_answers(monkeypatch, _api_error(429))
        scorer = _service_scorer(
            tmp_path,
            upstream.port,
            {"run": ("judge-api",), "metric": ()},
            run_entry="src/cand.py:run",
            code=_OUTPUT_SCORER,
            run_timeout=2,
        )
    else:
        _refuse_answer_writes(monkeypatch, _write_error(429)[1])
        scorer = _service_scorer(tmp_path, upstream.port, {"run": (), "metric": ("judge-api",)}, timeout=3)
    scorer.raw_provider_errors = judge
    with pytest.raises(BudgetReached, match="spent"):
        _score_or_error(scorer, {"input": 1})


def _stop_the_stage(*_: Any) -> dict[str, Any]:
    """Raise the budget stop as a metered stage call does.

    Raises:
        BudgetReached: Always.
    """
    raise BudgetReached("spent")


def test_a_lost_stage_budget_stop_answer_keeps_the_stop() -> None:
    """Keep the budget stop of a stage answer that the metric box refused, so the scorer can still stop the run."""
    relay = _StageRelay(
        {}, {}, response_dir="calls/000001/stages", max_concurrency=1, env={}, box=_RefusingBox(_write_error(503)[1])
    )  # type: ignore[arg-type]
    relay._run = _stop_the_stage  # type: ignore[method-assign]
    relay._call("double", "a" * 32, 1)
    relay.close()
    assert relay.unchecked
    assert relay.first_control() == {"code": "budget_reached", "message": "spent"}


@pytest.mark.parametrize("judge", [False, True], ids=["run", "judge"])
def test_a_lost_stage_budget_stop_answer_still_stops_the_evaluation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge: bool
) -> None:
    """A 503 on the metric box answer of a stage call's budget stop never hides the stop.

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Pytest patcher.
        judge: Whether the scorer runs for the judge.
    """
    monkeypatch.setattr(_StageRelay, "_run", _stop_the_stage)
    _refuse_answer_writes(monkeypatch, _write_error(503)[1])
    code = "from openascent import call\ndef score(repo_path, case=None):\n    return {'score': call('double', {'v': 3})['v']}\n"
    scorer, _ = _stage_scorer(tmp_path, code, RecordingRuntime(), {"double": STAGES["double"]})
    scorer._timeout_seconds = 3
    scorer.raw_provider_errors = judge
    with pytest.raises(BudgetReached, match="spent"):
        _score_or_error(scorer, {"input": 1})


def _stop_at_the_traffic(*_: Any, **__: Any) -> Any:
    """Raise the stop of a box that used its reserved traffic.

    Raises:
        BudgetReached: Always.
    """
    raise _traffic_stop()


@pytest.mark.parametrize("then", ["time.sleep(30)", "os._exit(3)", "sys.exit(2)", "return 0.5"])
def test_a_metric_cannot_hide_a_stage_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: str) -> None:
    """The metric catches the stop, then hangs, ends or returns; the run stops with the true cause (NW-c-1)."""
    monkeypatch.setattr(_StageRelay, "_run", _stop_at_the_traffic)
    code = (
        "import os, sys, time\nfrom openascent import call\n"
        "def score(repo_path, case=None):\n"
        "    try:\n        call('double', {'v': 3})\n    except BaseException:\n        pass\n"
        f"    {then}\n"
    )
    scorer, _ = _stage_scorer(tmp_path, code, RecordingRuntime(), {"double": STAGES["double"]})
    scorer._timeout_seconds = 3
    with pytest.raises(BudgetReached) as stopped:
        _score_or_error(scorer, {"input": 1})
    assert stopped.value.stop_cause == "sandbox_traffic"


def test_an_ordinary_stage_error_that_the_metric_catches_does_not_stop_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a budget or traffic stop ends the run; a stage that fails in the parent does not (NW-c-5)."""

    def broken(*_: Any, **__: Any) -> Any:
        """Fail like a stage box that could not start.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("no box")

    monkeypatch.setattr(_StageRelay, "_run", broken)
    code = (
        "from openascent import call, StageError\n"
        "def score(repo_path, case=None):\n"
        "    try:\n        call('double', {'v': 3})\n"
        "    except StageError as error:\n        return {'score': 0.5, 'feedback': str(error)}\n"
    )
    scorer, _ = _stage_scorer(tmp_path, code, RecordingRuntime(), {"double": STAGES["double"]})
    result = _score_or_error(scorer, {"input": 1})
    assert result["score"] == 0.5
    assert "could not run" in result["feedback"]


_KILLING_CANDIDATE = """
import os
import signal
import urllib.request


def run(value):
    try:
        urllib.request.urlopen(os.environ["ASCENT_SERVICE_JUDGE_API_URL"] + "grade", timeout=10)
    except Exception:
        pass
    os.kill(os.getppid(), signal.SIGKILL)
"""


def test_a_candidate_cannot_hide_a_service_stop(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The version ends its own supervisor after the stop, and the run still stops with the true cause (NW-c-1)."""
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    monkeypatch.setattr(repo_scorer, "relay_request", _stop_at_the_traffic)
    monkeypatch.setitem(globals(), "_SERVICE_CANDIDATE", _KILLING_CANDIDATE)
    scorer = _service_scorer(
        tmp_path,
        upstream.port,
        {"run": ("judge-api",), "metric": ()},
        run_entry="src/cand.py:run",
        code=_OUTPUT_SCORER,
        run_timeout=15,
    )
    with pytest.raises(BudgetReached) as stopped:
        _score_or_error(scorer, {"input": 1})
    assert stopped.value.stop_cause == "sandbox_traffic"


def test_a_temporary_answer_write_error_reaches_the_judge_as_temporary(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The judge's real score path gets the raw 429 of a metric answer write, so the judge stores a temporary failure.

    Args:
        tmp_path: Scratch folder.
        upstream: The stand-in service.
        monkeypatch: Pytest patcher.
    """
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    api, error = _write_error(429)
    _refuse_answer_writes(monkeypatch, error)
    scorer = _service_scorer(tmp_path, upstream.port, {"run": (), "metric": ("judge-api",)}, timeout=6)
    try:
        with pytest.raises(SandboxFilesystemWriteError) as raised:
            repo_judge._score(SimpleNamespace(scorers=[scorer]), "", [], label="candidate")  # type: ignore[arg-type]
    finally:
        scorer.close()
    assert raised.value is error
    assert sandbox_api_error(raised.value) is api
    assert repo_judge._temporary(raised.value)


def _service_relay(
    workspace: _Workspace,
    *,
    role: str,
    allowed: tuple[str, ...],
    services: Mapping[str, ServiceSpec],
    host: str = "judge.example.test",
    allowed_hosts: tuple[str, ...] | None = None,
    secret: str = "judge-secret-value",
    recorder: CallRecorder | None = None,
    env: Mapping[str, str] | None = None,
) -> _StageRelay:
    """Build a relay with no stage boxes that forwards to the given services.

    Args:
        workspace: Records the answers.
        role: The calling role.
        allowed: The services that role lists.
        services: The run's services.
        host: The host ``JUDGE_KEY`` belongs to.
        allowed_hosts: The run's allowed hosts for ``JUDGE_KEY``; ``None`` allows ``host``.
        secret: The value of ``JUDGE_KEY``.
        recorder: Writes each relayed call into the run record.
        env: The box's environment, such as its model route; empty when ``None``.

    Returns:
        The relay.
    """
    return _StageRelay(
        {},
        {},
        response_dir="calls/000001/stages",
        max_concurrency=2,
        env=dict(env or {}),
        candidate=workspace,  # type: ignore[arg-type]
        services=services,
        role=role,
        allowed=allowed,
        secrets={"JUDGE_KEY": secret},
        secret_hosts={"JUDGE_KEY": host},
        allowed_hosts={"JUDGE_KEY": (host,) if allowed_hosts is None else allowed_hosts},
        recorder=recorder,
    )


def _service_answer(
    relay: _StageRelay,
    workspace: _Workspace,
    name: str,
    path: str = "grade",
    method: str = "POST",
    headers: list[list[str]] | None = None,
    body: bytes = b"",
) -> dict[str, Any]:
    """Send one service frame through the relay and wait for its answer.

    Args:
        relay: The relay.
        workspace: Records the answers.
        name: The service the frame names.
        path: The request path under the service url.
        method: The request method.
        headers: The guest's headers.
        body: The guest's body.

    Returns:
        The answer the scorer box gets.
    """
    frame = {
        "id": "d" * 32,
        "service": name,
        "path": path,
        "method": method,
        "headers": headers or [],
        "body": base64.b64encode(body).decode("ascii"),
    }
    relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    deadline = time.monotonic() + 10
    while not workspace.writes and time.monotonic() < deadline:
        time.sleep(0.01)
    relay.close()
    [(_, text)] = workspace.writes
    return json.loads(text)


def test_a_role_that_does_not_list_the_service_is_refused(upstream: _Upstream) -> None:
    """The caller's role is checked in the relay; the refusal names the service and the role."""
    workspace = _Workspace()
    spec = ServiceSpec(secrets=("JUDGE_KEY",), url=f"http://judge.example.test:{upstream.port}/")
    relay = _service_relay(workspace, role="run", allowed=(), services={"judge": spec})
    assert relay.config("/work")["services"] == []
    answer = _service_answer(relay, workspace, "judge")
    assert answer["status"] == 403
    assert answer["error"] == ("Service 'judge' is not listed for the [run] role. Add it: [run] services = [\"judge\"]")
    assert upstream.requests == []


@pytest.mark.parametrize(
    ("name", "status", "message"),
    [
        ("nope", 404, "Service 'nope' is not in ascent.toml. Add a [services.nope] table."),
        ("github", 403, "only services with a url go through the relay"),
    ],
)
def test_unknown_services_and_catalog_connectors_are_refused(name: str, status: int, message: str) -> None:
    """Only a declared service with a url goes out; a catalog connector stays with its own broker."""
    workspace = _Workspace()
    services = {"github": ServiceSpec(secrets=("GITHUB_TOKEN",))}
    relay = _service_relay(workspace, role="metric", allowed=("github",), services=services)
    assert relay.config("/work")["services"] == []
    answer = _service_answer(relay, workspace, name)
    assert answer["status"] == status
    assert message in answer["error"]


@pytest.mark.parametrize(
    ("name", "status", "message"),
    [
        ("judge", 403, "Service 'judge' is not listed for the [metric] role."),
        ("Judge", 404, "Service 'Judge' is not in ascent.toml. Add a [services.Judge] table."),
        ("JUDGE", 404, "Service 'JUDGE' is not in ascent.toml."),
        ("judge/x", 404, "Service 'judge/x' is not in ascent.toml."),
        ("../judge", 404, "Service '../judge' is not in ascent.toml."),
        ("", 404, "is not in ascent.toml."),
    ],
)
def test_a_name_that_only_looks_like_a_declared_service_is_unknown(
    upstream: _Upstream, name: str, status: int, message: str
) -> None:
    """Service names match exactly, as TOML tables do: another case or a slash is a 404, never the declared service."""
    workspace = _Workspace()
    spec = ServiceSpec(secrets=("JUDGE_KEY",), url=f"http://judge.example.test:{upstream.port}/")
    relay = _service_relay(workspace, role="metric", allowed=(), services={"judge": spec})
    answer = _service_answer(relay, workspace, name)
    assert answer["status"] == status
    assert message in answer["error"]
    assert upstream.requests == []


def test_a_service_whose_host_resolves_to_a_private_address_is_refused(upstream: _Upstream) -> None:
    """The relay resolves the host and refuses loopback, so a url cannot reach the parent's own network."""
    workspace = _Workspace()
    spec = ServiceSpec(secrets=("JUDGE_KEY",), url=f"http://127.0.0.1:{upstream.port}/")
    relay = _service_relay(workspace, role="metric", allowed=("judge",), services={"judge": spec}, host="127.0.0.1")
    assert relay.config("/work")["services"] == ["judge"]
    answer = _service_answer(relay, workspace, "judge")
    assert answer == {"status": 502, "error": "Service 'judge' could not be reached."}
    assert upstream.requests == []


class _Echo:
    """Serve an upstream that echoes the Authorization header, or redirects, and record each path."""

    def __init__(self) -> None:
        """Start the server on a free port."""
        self.paths: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.location = "/leak"
        self.release = threading.Event()
        echo = self

        class Handler(http.server.BaseHTTPRequestHandler):
            """Echo the key at ``/echo``, redirect at ``/redirect``, and answer anything else."""

            def do_GET(self) -> None:
                """Record the path and answer it."""
                echo.paths.append(self.path)
                echo.headers.append({key.lower(): value for key, value in self.headers.items()})
                if self.path.endswith("/redirect"):
                    self.send_response(302)
                    self.send_header("Location", echo.location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path.startswith("/geocode"):
                    # The Google Geocoding API reads its key from ?key=; echo it back in every place (SKY-630).
                    [key] = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("key", [""])[-1:]
                    payload = json.dumps({"seen": key, "path": self.path}).encode()
                    self.send_response(302 if "/redirect" in self.path else 200)
                    self.send_header("X-Echo", key)
                    self.send_header("Location", self.path)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                key = self.headers.get("Authorization", "")
                token = key.partition(" ")[2]
                if self.path.endswith("/split"):
                    # No Content-Length: the body ends when the connection closes, so the two halves arrive apart.
                    self.send_response(200)
                    self.end_headers()
                    half = len(token) // 2
                    for part in (b'{"seen": "' + token[:half].encode(), token[half:].encode() + b'"}'):
                        self.wfile.write(part)
                        self.wfile.flush()
                        time.sleep(0.05)
                    return
                if self.path.endswith("/result"):
                    # The MCP SDK answers a POST tool call with an event stream that ends after its result.
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b'event: message\ndata: {"result": {}}\n\n')
                    return
                if self.path.endswith("/events") or self.path.endswith("/large"):
                    # No Content-Length: an event stream ends when the connection closes.
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    if self.path.endswith("/large"):
                        for _ in range(5):
                            self.wfile.write(b"data: " + b"x" * (1024 * 1024) + b"\n\n")
                        return
                    half = len(token) // 2
                    parts = (b'data: {"seen": "' + token[:half].encode(), token[half:].encode() + b'"}\n\n')
                    for part in parts:
                        self.wfile.write(part)
                        self.wfile.flush()
                        time.sleep(0.05)
                    echo.release.wait(10)
                    self.wfile.write(b"data: last\n\n")
                    return
                if self.path.endswith("/big"):
                    payload = b"x" * (4 * 1024 * 1024 + 1)
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if self.path.endswith("/base64"):
                    key = base64.b64encode(token.encode()).decode()
                elif self.path.endswith("/percent"):
                    key = urllib.parse.quote(token, safe="")
                payload = json.dumps({"seen": key}).encode()
                self.send_response(200)
                self.send_header("X-Echo", key)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self) -> None:
                """Read the body, then answer as for a GET."""
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.do_GET()

            def log_message(self, format: str, *args: Any) -> None:
                """Keep the test output quiet."""

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        """Stop the server."""
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def echo(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Echo]:
    """Run an echoing upstream and resolve ``judge.example.test`` to it.

    Yields:
        The running upstream.
    """
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    server = _Echo()
    yield server
    server.close()


def _echo_relay(workspace: _Workspace, port: int, **hosts: Any) -> _StageRelay:
    """Build a metric relay to the echo upstream with ``JUDGE_KEY`` in its Authorization header.

    Args:
        workspace: Records the answers.
        port: The upstream's port.
        **hosts: ``host``, ``allowed_hosts`` and ``secret`` overrides for ``_service_relay``.

    Returns:
        The relay.
    """
    spec = ServiceSpec(
        secrets=("JUDGE_KEY",),
        url=f"http://judge.example.test:{port}/",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
    )
    return _service_relay(workspace, role="metric", allowed=("judge",), services={"judge": spec}, **hosts)


def test_an_upstream_that_echoes_the_key_gives_the_box_only_the_redacted_form(echo: _Echo) -> None:
    """The upstream gets the key, and the box gets ``[REDACTED]`` in both the body and the headers (E56)."""
    workspace = _Workspace()
    answer = _service_answer(_echo_relay(workspace, echo.port), workspace, "judge", path="echo", method="GET")

    assert answer["status"] == 200
    body = base64.b64decode(answer["body"]).decode()
    assert json.loads(body) == {"seen": "[REDACTED]"}
    assert ["X-Echo", "[REDACTED]"] in answer["headers"]
    assert "judge-secret-value" not in json.dumps(answer)
    assert echo.paths == ["/echo"]


def _query_relay(workspace: _Workspace, port: int, **hosts: Any) -> _StageRelay:
    """Build a metric relay to the echo upstream with a plain ``key`` query and ``JUDGE_KEY`` in a header.

    Args:
        workspace: Records the answers.
        port: The upstream's port.
        **hosts: ``host``, ``allowed_hosts``, ``secret`` and ``recorder`` overrides for ``_service_relay``.

    Returns:
        The relay.
    """
    spec = ServiceSpec(
        secrets=("JUDGE_KEY",),
        url=f"http://judge.example.test:{port}/geocode",
        headers={"X-Goog-Api-Key": "${JUDGE_KEY}"},
        query={"key": "plain-value"},
    )
    return _service_relay(workspace, role="metric", allowed=("judge",), services={"judge": spec}, **hosts)


def _sent_query(path: str) -> dict[str, list[str]]:
    """Return the query parameters of a path the upstream got.

    Args:
        path: The request path with its query.

    Returns:
        Each parameter's values, in order.
    """
    return urllib.parse.parse_qs(urllib.parse.urlsplit(path).query, keep_blank_values=True)


def test_a_header_secret_fills_next_to_the_declared_plain_query(echo: _Echo) -> None:
    """The upstream gets the key in its header and the plain query next to the guest's (SKY-630, SKY-1000)."""
    workspace = _Workspace()

    answer = _service_answer(
        _query_relay(workspace, echo.port), workspace, "judge", path="json?address=Tel+Aviv", method="GET"
    )

    assert answer["status"] == 200
    [path] = echo.paths
    assert path.startswith("/geocode/json?")
    assert _sent_query(path) == {"address": ["Tel Aviv"], "key": ["plain-value"]}
    assert echo.headers[0]["x-goog-api-key"] == "judge-secret-value"
    assert "judge-secret-value" not in json.dumps(answer)


@pytest.mark.parametrize("guest", ["key=guest", "KEY=guest", "key=", "Key=a&key=b", "a=1;key=guest"])
def test_a_guest_query_parameter_cannot_replace_the_declared_value(echo: _Echo, guest: str) -> None:
    """A guest parameter with a declared name, in any case, is dropped; only the declared value goes out (SKY-630)."""
    workspace = _Workspace()

    answer = _service_answer(
        _query_relay(workspace, echo.port), workspace, "judge", path=f"json?{guest}&address=a", method="GET"
    )

    assert answer["status"] == 200
    [path] = echo.paths
    sent = _sent_query(path)
    assert (sent["address"], sent["key"]) == (["a"], ["plain-value"])
    assert "guest" not in path


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("json?key=${JUDGE_KEY}", b""),
        ("json?key=%24%7BJUDGE_KEY%7D", b""),
        ("json", b'{"key": "${JUDGE_KEY}"}'),
        ("v1/${JUDGE_KEY}/x", b""),
        ("bot%24%7BJUDGE_KEY%7D/send", b""),
    ],
    ids=["url", "encoded-url", "body", "path", "encoded-path"],
)
def test_a_secret_outside_a_header_is_refused_with_a_reason(echo: _Echo, path: str, body: bytes) -> None:
    """A guest ``${JUDGE_KEY}`` in the url or body to the secret's own host gets a 403, and nothing goes out (SKY-1000)."""
    sink = _CallSink()
    workspace = _Workspace()
    relay = _query_relay(workspace, echo.port, recorder=CallRecorder(sink, "opt-1", "cand-1", ""))

    answer = _service_answer(relay, workspace, "judge", path=path, body=body)

    assert answer["status"] == 403
    assert "secret JUDGE_KEY can go only in a request header" in answer["error"]
    assert "judge.example.test" in answer["error"]
    assert "judge-secret-value" not in json.dumps(answer)
    assert echo.paths == []
    [(_, call, _)] = sink.calls
    assert call["status"] == "refused"
    assert "judge-secret-value" not in repr(call)


def test_a_path_placeholder_that_names_no_run_secret_keeps_the_path_error(echo: _Echo) -> None:
    """A ``${HOME}`` in the path names no run secret, so it gets the path check's 400 as before (SKY-1000)."""
    workspace = _Workspace()

    answer = _service_answer(_echo_relay(workspace, echo.port), workspace, "judge", path="v1/${HOME}/x", method="GET")

    assert answer == {"status": 400, "error": "Service 'judge' got a path outside its url."}
    assert echo.paths == []


def test_a_deeply_encoded_path_is_refused_fast(echo: _Echo) -> None:
    """A path still encoded after three decode passes is refused in under one second, not in quadratic time (SKY-1000).

    The path check gets 200,000 layers. The relay gets 20,000, because httpx
    refuses a url as long as 200,000 layers before any check runs.
    """
    workspace = _Workspace()

    started = time.monotonic()
    unsafe = _unsafe_path("%" + "25" * 200_000)
    path = "%" + "25" * 20_000
    answer = _service_answer(_echo_relay(workspace, echo.port), workspace, "judge", path=path, method="GET")

    assert time.monotonic() - started < 1
    assert unsafe
    assert answer["status"] == 403
    assert "encoded too many times to check" in answer["error"]
    assert echo.paths == []


# The proposer relay's refused paths (test_scoped_relay.py), relative to one service or MCP server.
_LEAVING_PATHS = [
    "../_sandbox",
    "%2e%2e/x",
    "../other/",
    "a/%2E%2E/b",
    "%252e%252e/x",
    "..\\x",
    "..%5cx",
    "..;/x",
    "x/..%5c..%5cadmin",
    "..%00/admin",
    "a;b",
    "..%3F",
    "..%3Fx",
    "..%253F/x",
    "..%23",
    "..%2523",
    "x/..%3F/..%3F",
    "%c0%ae%c0%ae/x",
    "a%20b",
    "%EF%BC%8E%EF%BC%8E/x",
    "./a",
    "x#y",
]


@pytest.mark.parametrize("path", _LEAVING_PATHS)
def test_a_service_path_that_could_leave_the_service_is_refused(echo: _Echo, path: str) -> None:
    """A [run] or [metric] service path gets the proposer relay's check, so nothing leaves the parent (SKY-622)."""
    sink = _CallSink()
    workspace = _Workspace()
    relay = _echo_relay(workspace, echo.port, recorder=CallRecorder(sink, "opt-1", "cand-1", ""))

    answer = _service_answer(relay, workspace, "judge", path=path, method="GET")

    assert answer == {"status": 400, "error": "Service 'judge' got a path outside its url."}
    assert echo.paths == []
    assert sink.calls == []


@pytest.mark.parametrize(("path", "sent"), [("v2/a..b/item.json", "/v2/a..b/item.json"), ("item?q=a;b", "/item?q=a;b")])
def test_a_plain_service_sub_path_and_any_query_go_out(echo: _Echo, path: str, sent: str) -> None:
    """A deeper path of plain characters passes, and the allowlist does not read the query."""
    workspace = _Workspace()

    answer = _service_answer(_echo_relay(workspace, echo.port), workspace, "judge", path=path, method="GET")

    assert answer["status"] == 200
    assert echo.paths == [sent]


@pytest.mark.parametrize(
    ("base", "target", "under"),
    [
        ("http://h/api", "http://h/api", True),
        ("http://h/api", "http://h/api/x?q=1", True),
        ("http://h/api/", "http://h/api/x", True),
        ("http://h", "http://h/anything", True),
        ("http://h/api", "http://h/apix", False),
        ("http://h/api", "http://h/ap%69x", False),
        ("http://h/api", "http://h/", False),
    ],
)
def test_a_service_url_stays_under_its_declared_path_as_a_directory(base: str, target: str, under: bool) -> None:
    """Base ``/api`` allows ``/api`` and ``/api/x``, never a sibling such as ``/apix``.

    Args:
        base: The service's declared url.
        target: The url the relay would call.
        under: Whether the relay may call it.
    """
    assert repo_scorer._under(httpx.URL(target), httpx.URL(base)) is under


def test_a_service_never_gets_the_guest_accept_encoding_or_range(echo: _Echo) -> None:
    """The answer comes back decoded and whole, so the masker sees each filled secret in one piece (SKY-622)."""
    workspace = _Workspace()
    headers = [["Accept-Encoding", "br-from-guest"], ["Range", "bytes=0-3"], ["X-Guest", "kept"]]

    answer = _service_answer(
        _echo_relay(workspace, echo.port), workspace, "judge", path="echo", method="GET", headers=headers
    )

    assert answer["status"] == 200
    [sent] = echo.headers
    assert "range" not in sent
    assert sent.get("accept-encoding") != "br-from-guest"
    assert sent["x-guest"] == "kept"
    assert json.loads(base64.b64decode(answer["body"])) == {"seen": "[REDACTED]"}


_REDIRECT_TARGETS = pytest.mark.parametrize(
    "location",
    ["/leak", "http://judge.example.test:{port}/leak", "http://elsewhere.example.test:{port}/leak"],
    ids=["same-host-path", "allowed-host-url", "other-host-url"],
)


@_REDIRECT_TARGETS
def test_a_redirect_comes_back_to_the_box_and_is_never_followed(echo: _Echo, location: str) -> None:
    """The relay returns the 302 as it is, to the allowed host or another one, so the key goes nowhere else (E53)."""
    echo.location = location.format(port=echo.port)
    sink = _CallSink()
    workspace = _Workspace()
    relay = _echo_relay(workspace, echo.port, recorder=CallRecorder(sink, "opt-1", "cand-1", ""))
    answer = _service_answer(relay, workspace, "judge", path="redirect", method="GET")

    assert answer["status"] == 302
    assert ["Location", echo.location] in answer["headers"]
    assert echo.paths == ["/redirect"]
    [(_, call, _)] = sink.calls
    assert (call["kind"], call["target"], call["status"]) == ("host", "judge.example.test", "ok")


def test_a_header_secret_in_a_redirect_location_comes_back_redacted(echo: _Echo) -> None:
    """A 302 whose Location repeats the header key reaches the box without the key (SKY-1000)."""
    echo.location = "/leak?key=judge-secret-value"
    workspace = _Workspace()

    answer = _service_answer(_echo_relay(workspace, echo.port), workspace, "judge", path="redirect", method="GET")

    assert answer["status"] == 302
    assert ["Location", "/leak?key=[REDACTED]"] in answer["headers"]
    assert "judge-secret-value" not in json.dumps(answer)


def test_an_unreachable_header_service_keeps_the_secret_out_of_errors_and_logs(
    echo: _Echo, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed connect returns a plain 502, and neither the record nor a log line holds the header key (SKY-1000)."""
    sink = _CallSink()
    workspace = _Workspace()
    port = echo.port
    echo.close()
    relay = _echo_relay(workspace, port, recorder=CallRecorder(sink, "opt-1", "cand-1", ""))

    with caplog.at_level(logging.DEBUG):
        answer = _service_answer(relay, workspace, "judge", path="echo", method="GET")

    assert answer == {"status": 502, "error": "Service 'judge' could not be reached."}
    logged = "\n".join(record.getMessage() + str(record.exc_info or "") for record in caplog.records)
    assert "judge-secret-value" not in logged
    [(_, call, secrets)] = sink.calls
    assert call["status"] == "failed"
    assert "judge-secret-value" not in str(call.get("failure_reason"))
    assert "judge-secret-value" in secrets


def test_a_key_split_across_two_streamed_chunks_comes_back_redacted(echo: _Echo) -> None:
    """The relay reads the whole answer before it redacts, so a key cut across two chunks is still hidden (E56)."""
    workspace = _Workspace()
    answer = _service_answer(_echo_relay(workspace, echo.port), workspace, "judge", path="split", method="GET")

    assert answer["status"] == 200
    assert json.loads(base64.b64decode(answer["body"])) == {"seen": "[REDACTED]"}
    assert echo.paths == ["/split"]


@pytest.mark.parametrize(
    ("path", "encode"),
    [
        ("echo", lambda token: token),
        ("base64", lambda token: base64.b64encode(token.encode()).decode()),
        ("percent", lambda token: urllib.parse.quote(token, safe="")),
    ],
)
def test_a_re_encoded_key_echo_is_redacted(echo: _Echo, path: str, encode: Any) -> None:
    """A key echoed raw, base64-encoded or percent-encoded reaches neither the box nor the run record (E56, E28)."""
    secret = "judge/secret+value=1"
    sink = _CallSink()
    workspace = _Workspace()
    relay = _echo_relay(workspace, echo.port, secret=secret, recorder=CallRecorder(sink, "opt-1", "cand-1", ""))
    answer = _service_answer(relay, workspace, "judge", path=path, method="GET")

    assert answer["status"] == 200
    assert encode(secret) not in json.dumps(answer)
    assert json.loads(base64.b64decode(answer["body"])) == {"seen": "[REDACTED]"}
    [(_, call, secrets)] = sink.calls
    assert call["status"] == "ok"
    assert encode(secret) not in json.dumps(call, default=str)
    # The store masks each listed form in every field it writes; a base64 form is listed without its padding.
    assert encode(secret).rstrip("=") in secrets


@pytest.mark.parametrize(
    ("hosts", "fragment"),
    [
        ({"host": "other.example.test"}, "JUDGE_KEY"),
        ({"allowed_hosts": ()}, "JUDGE_KEY"),
        ({"allowed_hosts": ("elsewhere.example.test",)}, "JUDGE_KEY"),
    ],
)
def test_a_secret_outside_its_host_or_the_allowed_hosts_is_refused(
    echo: _Echo, hosts: dict[str, Any], fragment: str
) -> None:
    """The relay sends nothing when the secret belongs to another host or the run does not allow the host (E50, E52)."""
    workspace = _Workspace()
    answer = _service_answer(_echo_relay(workspace, echo.port, **hosts), workspace, "judge", path="echo", method="GET")

    assert answer["status"] == 403
    assert answer["error"].startswith("Service 'judge' was refused: ")
    assert fragment in answer["error"]
    assert "judge-secret-value" not in answer["error"]
    assert echo.paths == []


def test_a_metric_that_does_not_list_the_service_gets_the_fix_in_the_error(echo: _Echo) -> None:
    """The metric's refusal names the exact line to add, and the run records the refused call (E55, E28)."""
    sink = _CallSink()
    workspace = _Workspace()
    spec = ServiceSpec(secrets=("JUDGE_KEY",), url=f"http://judge.example.test:{echo.port}/")
    relay = _service_relay(
        workspace,
        role="metric",
        allowed=(),
        services={"judge-api": spec},
        recorder=CallRecorder(sink, "opt-1", "cand-1", ""),
    )

    answer = _service_answer(relay, workspace, "judge-api")

    assert answer["status"] == 403
    assert answer["error"].endswith('Add it: [metric] services = ["judge-api"]')
    assert echo.paths == []
    [(_, call, _)] = sink.calls
    assert (call["candidate_id"], call["role"], call["kind"]) == ("cand-1", "metric", "host")
    assert (call["target"], call["status"], call["failure_reason"]) == ("judge-api", "refused", answer["error"])


def _mcp_relay(
    workspace: _Workspace,
    role: str,
    mcp: RoleEnvironment,
    *,
    services: Mapping[str, ServiceSpec] | None = None,
    secret: str = "judge-secret-value",
    recorder: CallRecorder | None = None,
    max_concurrency: int = 2,
    env: Mapping[str, str] | None = None,
) -> _StageRelay:
    """Build a relay with no stage boxes that forwards to the role's MCP servers.

    Args:
        workspace: Records the answers.
        role: The calling role.
        mcp: The role with the servers of its own MCP file.
        services: The run's services, which the role also lists.
        secret: The value of ``JUDGE_KEY``.
        recorder: Writes each relayed call into the run record.
        max_concurrency: The size of the service and MCP call pool.
        env: The box's environment, such as its model route; empty when ``None``.

    Returns:
        The relay.
    """
    return _StageRelay(
        {},
        {},
        response_dir="calls/000001/stages",
        max_concurrency=max_concurrency,
        env=dict(env or {}),
        candidate=workspace,  # type: ignore[arg-type]
        services=services,
        role=role,
        allowed=tuple(services or ()),
        mcp=mcp,
        secrets={"JUDGE_KEY": secret},
        secret_hosts={"JUDGE_KEY": "judge.example.test"},
        allowed_hosts={"JUDGE_KEY": ("judge.example.test",)},
        recorder=recorder,
    )


def _mcp_answer(
    relay: _StageRelay, workspace: _Workspace, name: str, path: str = "", body: bytes = b""
) -> dict[str, Any]:
    """Send one MCP frame through the relay and wait for its answer.

    Args:
        relay: The relay.
        workspace: Records the answers.
        name: The server the frame names.
        path: The request path under the server's url.
        body: A JSON-RPC body to POST; empty sends a GET with no body.

    Returns:
        The answer the box gets.
    """
    frame = {
        "id": "e" * 32,
        "mcp": name,
        "path": path,
        "method": "POST" if body else "GET",
        "headers": [],
        "body": base64.b64encode(body).decode(),
    }
    relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    deadline = time.monotonic() + 10
    while not workspace.writes and time.monotonic() < deadline:
        time.sleep(0.01)
    relay.close()
    [(_, text)] = workspace.writes
    return json.loads(text)


def _mcp_role(port: int, endpoint: str = "echo") -> RoleEnvironment:
    """Return a role whose MCP file holds one ``search`` server on the echo upstream.

    Args:
        port: The upstream's port.
        endpoint: The server url's path.

    Returns:
        The role.
    """
    server = McpServer(
        name="search",
        url=f"http://judge.example.test:{port}/{endpoint}",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
    )
    return RoleEnvironment(mcp=".mcp.json", mcp_servers=(server,))


def test_an_mcp_server_gets_the_key_and_the_box_gets_only_the_redacted_form(echo: _Echo) -> None:
    """An MCP call goes to the exact declared url with the key filled, and the echo comes back redacted (E49, E56)."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port))
    assert relay.config("/work")["mcp"] == ["search"]
    assert relay.config("/work")["mcp_file"] == ".mcp.json"

    answer = _mcp_answer(relay, workspace, "search")

    assert answer["status"] == 200
    assert json.loads(base64.b64decode(answer["body"])) == {"seen": "[REDACTED]"}
    assert ["X-Echo", "[REDACTED]"] in answer["headers"]
    assert "judge-secret-value" not in json.dumps(answer)
    assert echo.paths == ["/echo"]


def _mcp_stream(relay: _StageRelay, workspace: _Workspace, echo: _Echo, first: int = 2) -> list[dict[str, Any]]:
    """Send one MCP GET frame, wait for its first answers, release the echo's last event, then read to the end.

    Args:
        relay: The relay.
        workspace: Records the answers.
        echo: The upstream, which holds its last event until released.
        first: How many answers must arrive before the release.

    Returns:
        The answer and each part, in the order they were written.
    """
    frame = {"id": "e" * 32, "mcp": "search", "path": "", "method": "GET", "headers": [], "body": ""}
    relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    deadline = time.monotonic() + 10
    while len(workspace.writes) < first and time.monotonic() < deadline:
        time.sleep(0.01)
    early = len(workspace.writes)
    echo.release.set()
    while not (workspace.writes and json.loads(workspace.writes[-1][1]).get("more") is False):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    relay.close()
    assert early >= first
    return [json.loads(text) for _, text in workspace.writes]


def test_an_mcp_event_stream_passes_each_event_on_and_hides_a_key_cut_across_chunks(echo: _Echo) -> None:
    """A GET event stream reaches the box event by event, before it ends, and the key split in two never shows."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port, "events"))

    answers = _mcp_stream(relay, workspace, echo)

    paths = [path for path, _ in workspace.writes]
    assert paths == [f"calls/000001/stages/{'e' * 32}.json"] + [
        f"calls/000001/stages/{'e' * 32}.{part}.json" for part in range(1, len(paths))
    ]
    assert answers[0]["status"] == 200
    assert ["Content-Type", "text/event-stream"] in answers[0]["headers"]
    assert all(answer["more"] for answer in answers[:-1])
    assert answers[-1] == {"more": False}
    body = b"".join(base64.b64decode(answer.get("body") or "") for answer in answers)
    assert body == b'data: {"seen": "[REDACTED]"}\n\ndata: last\n\n'
    assert "judge-secret-value" not in json.dumps(answers)


@pytest.mark.parametrize(("endpoint", "streamed"), [("big", False), ("large", True)])
def test_an_mcp_answer_over_4_mib_is_refused(echo: _Echo, endpoint: str, streamed: bool) -> None:
    """The 4 MiB cap holds for an MCP answer, and for an event stream in all; the stream then ends with the error."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port, endpoint))
    if not streamed:
        answer = _mcp_answer(relay, workspace, "search")
        assert answer == {"status": 502, "error": "MCP server 'search' answered with more than 4 MiB."}
        return
    answers = _mcp_stream(relay, workspace, echo, first=1)
    assert answers[0]["status"] == 200
    assert answers[-1] == {"more": False, "error": "MCP server 'search' answered with more than 4 MiB."}
    assert sum(len(base64.b64decode(answer.get("body") or "")) for answer in answers) <= 4 * 1024 * 1024


def _open_stream(relay: _StageRelay, workspace: _Workspace) -> None:
    """Send one MCP GET frame and wait until its answer and first part arrive, while the echo holds its last event.

    Args:
        relay: The relay.
        workspace: Records the answers.
    """
    frame = {"id": "e" * 32, "mcp": "search", "path": "", "method": "GET", "headers": [], "body": ""}
    relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    deadline = time.monotonic() + 10
    while len(workspace.writes) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_an_open_mcp_event_stream_leaves_the_call_pool_free(echo: _Echo) -> None:
    """With one call worker, an MCP POST gets its answer while a GET event stream stays open."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port, "events"), max_concurrency=1)
    _open_stream(relay, workspace)
    frame = {
        "id": "f" * 32,
        "mcp": "search",
        "path": "echo",
        "method": "POST",
        "headers": [],
        "body": base64.b64encode(b"{}").decode(),
    }
    relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    answer_path = f"calls/000001/stages/{'f' * 32}.json"
    deadline = time.monotonic() + 10
    while answer_path not in [path for path, _ in workspace.writes]:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert not echo.release.is_set()
    echo.release.set()
    while json.loads(workspace.writes[-1][1]).get("more") is not False:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    relay.close()
    answer = json.loads(dict(workspace.writes)[answer_path])
    assert answer["status"] == 200
    assert json.loads(base64.b64decode(answer["body"])) == {"seen": "[REDACTED]"}


def test_full_mcp_listeners_never_cost_a_tool_call_its_result(echo: _Echo) -> None:
    """With every stream place held by GET listeners, a POST event stream still gets its result.

    A further GET listener gets a 503 and never reaches the server, so no refused request runs upstream.
    """
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port, "events"), max_concurrency=repo_scorer._MCP_STREAMS + 1)
    listeners = [f"{index:032x}" for index in range(repo_scorer._MCP_STREAMS + 1)]
    deadline = time.monotonic() + 10
    for identity in listeners[:-1]:
        frame = {"id": identity, "mcp": "search", "path": "", "method": "GET", "headers": [], "body": ""}
        relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    while not all(f"calls/000001/stages/{identity}.json" in dict(workspace.writes) for identity in listeners[:-1]):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    frames = [
        {"id": listeners[-1], "mcp": "search", "path": "", "method": "GET", "headers": [], "body": ""},
        {
            "id": "f" * 32,
            "mcp": "search",
            "path": "result",
            "method": "POST",
            "headers": [],
            "body": base64.b64encode(b'{"method": "tools/call"}').decode(),
        },
    ]
    for frame in frames:
        relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    answers = [f"calls/000001/stages/{frame['id']}.json" for frame in frames]
    while not all(path in dict(workspace.writes) for path in answers):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    refused, result = (json.loads(dict(workspace.writes)[path]) for path in answers)
    echo.release.set()
    relay.close()
    assert refused == {"status": 503, "error": "MCP server 'search' has 4 event streams open already."}
    assert result["status"] == 200
    assert "more" not in result
    assert base64.b64decode(result["body"]) == b'event: message\ndata: {"result": {}}\n\n'
    assert echo.paths.count("/events") == repo_scorer._MCP_STREAMS
    assert echo.paths.count("/events/result") == 1


def test_an_mcp_event_stream_stops_when_the_box_side_leaves(echo: _Echo) -> None:
    """A stop frame from the box ends the parent's stream at its next event, with no more parts and no end part."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port, "events"))
    _open_stream(relay, workspace)
    time.sleep(0.2)
    written = len(workspace.writes)
    relay.output("stdout", relay._prefix + json.dumps({"role": relay._role, "id": "a" * 32, "stop": "e" * 32}) + "\n")
    echo.release.set()
    deadline = time.monotonic() + 10
    while relay._open_streams:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    relay.close()
    assert len(workspace.writes) == written
    assert all(json.loads(text).get("more") is not False for _, text in workspace.writes)
    assert not relay._abandoned


@pytest.mark.parametrize("endpoint", ["events", "large", "big"])
def test_an_mcp_listener_frees_its_stream_place_when_it_ends(echo: _Echo, endpoint: str) -> None:
    """A GET listener frees its place on a normal end, on the 4 MiB cap mid-stream, and on the cap before the head."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port, endpoint))
    if endpoint == "big":
        assert _mcp_answer(relay, workspace, "search")["status"] == 502
    else:
        assert _mcp_stream(relay, workspace, echo, first=1)[-1]["more"] is False
    assert not relay._open_streams
    assert not relay._abandoned


def test_an_mcp_listener_frees_its_stream_place_when_the_answer_fails(
    echo: _Echo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A box error while the listener's first answer is written still frees its place for later listeners."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port, "events"))
    tried = threading.Event()

    def fail(path: str, text: str) -> tuple[str, ...] | None:
        """Fail like a box whose write broke.

        Args:
            path: Where the answer goes.
            text: The answer.

        Raises:
            ServiceError: Always.
        """
        tried.set()
        raise ServiceError("The box could not write the answer.")

    monkeypatch.setattr(workspace, "answer", fail)
    frame = {"id": "e" * 32, "mcp": "search", "path": "", "method": "GET", "headers": [], "body": ""}
    relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    assert tried.wait(10)
    deadline = time.monotonic() + 2
    while relay._open_streams and time.monotonic() < deadline:
        time.sleep(0.01)
    echo.release.set()
    relay.close()
    assert not relay._open_streams


@pytest.mark.parametrize("path", ["//evil.example.test/x", "http://evil.example.test/x", "@evil.example.test/x"])
def test_an_mcp_path_that_names_another_host_stays_on_the_declared_host(echo: _Echo, path: str) -> None:
    """A guest path is joined under the declared url, so a path that names another host still goes to the judge.

    The 400 "path outside its url" check in ``_request`` stays as a second guard; this join leaves no path that reaches it.
    """
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port))

    answer = _mcp_answer(relay, workspace, "search", path=path)

    assert answer["status"] == 200
    assert echo.paths == ["/echo/" + path.lstrip("/")]
    assert "judge-secret-value" not in json.dumps(answer)


@pytest.mark.parametrize("path", _LEAVING_PATHS)
def test_an_mcp_path_that_could_leave_the_server_is_refused(echo: _Echo, path: str) -> None:
    """An MCP path gets the same check as a service path, so the server's secret never goes elsewhere (SKY-622)."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port))

    answer = _mcp_answer(relay, workspace, "search", path=path)

    assert answer == {"status": 400, "error": "MCP server 'search' got a path outside its url."}
    assert echo.paths == []


def test_a_plain_mcp_sub_path_still_reaches_the_server(echo: _Echo) -> None:
    """A plain path under the declared url goes out with the key filled, and the echo comes back redacted."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port))

    answer = _mcp_answer(relay, workspace, "search", path="v2/a..b/item?q=a;b")

    assert answer["status"] == 200
    assert json.loads(base64.b64decode(answer["body"])) == {"seen": "[REDACTED]"}
    assert echo.paths == ["/echo/v2/a..b/item?q=a;b"]


class _CallSink:
    """Keep each run call the relay records, with the secret forms the store must remove."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.calls: list[tuple[str, dict[str, Any], list[str]]] = []
        self.threads: list[str] = []

    def record_call(self, optimization_id: str, call: dict[str, Any], secrets: list[str]) -> int:
        """Keep one call.

        Args:
            optimization_id: The run.
            call: The call fields.
            secrets: The secret forms the store removes.

        Returns:
            The call's sequence number.
        """
        self.calls.append((optimization_id, call, secrets))
        self.threads.append(threading.current_thread().name)
        return len(self.calls)


@pytest.mark.parametrize("kind", ["host", "mcp"])
def test_a_relayed_call_is_recorded_under_its_role_and_kind_with_the_key_marked_secret(echo: _Echo, kind: str) -> None:
    """Each service and MCP call writes one run call for its role, and the store gets the key to remove (E28)."""
    sink = _CallSink()
    recorder = CallRecorder(sink, "opt-1", "cand-1", "")
    workspace = _Workspace()
    if kind == "mcp":
        relay = _mcp_relay(workspace, "run", _mcp_role(echo.port), recorder=recorder)
        answer = _mcp_answer(relay, workspace, "search")
    else:
        spec = ServiceSpec(
            secrets=("JUDGE_KEY",),
            url=f"http://judge.example.test:{echo.port}/",
            headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        )
        relay = _service_relay(
            workspace, role="metric", allowed=("judge",), services={"judge": spec}, recorder=recorder
        )
        answer = _service_answer(relay, workspace, "judge", path="echo", method="GET")

    assert answer["status"] == 200
    [(optimization_id, call, secrets)] = sink.calls
    assert optimization_id == "opt-1"
    assert (call["candidate_id"], call["role"], call["kind"]) == ("cand-1", "run" if kind == "mcp" else "metric", kind)
    target = f"search@judge.example.test:{echo.port}/" if kind == "mcp" else "judge.example.test"
    assert (call["target"], call["status"]) == (target, "ok")
    assert "judge-secret-value" in secrets


@pytest.mark.parametrize("kind", ["host", "mcp"])
def test_a_relayed_call_that_echoes_the_model_route_key_leaks_it_into_no_record(echo: _Echo, kind: str) -> None:
    """The box's model route key is masked, raw and JSON-escaped, in its service and MCP records (E28, SKY-637)."""
    store = _run_call_store()
    recorder = CallRecorder(store, "opt-1", "cand-1", "")
    workspace = _Workspace()
    route = {ENV_API_KEY: _GATEWAY_KEY, ENV_MODEL: "fixture/text"}
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"key": _GATEWAY_KEY}}).encode()
    frame = {"id": "e" * 32, "method": "POST", "headers": [], "body": base64.b64encode(body).decode()}
    if kind == "mcp":
        relay = _mcp_relay(workspace, "run", _mcp_role(echo.port), recorder=recorder, env=route)
        frame |= {"mcp": "search", "path": ""}
    else:
        spec = ServiceSpec(
            secrets=("JUDGE_KEY",),
            url=f"http://judge.example.test:{echo.port}/",
            headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        )
        relay = _service_relay(
            workspace, role="metric", allowed=("judge",), services={"judge": spec}, recorder=recorder, env=route
        )
        frame |= {"service": "judge", "path": "echo"}
    relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    deadline = time.monotonic() + 10
    while not workspace.writes and time.monotonic() < deadline:
        time.sleep(0.01)
    relay.close()

    assert json.loads(workspace.writes[0][1])["status"] == 200
    [stored] = store.list_calls("opt-1", "cand-1")
    assert (stored["kind"], stored["status"]) == (kind, "ok")
    escaped = json.dumps(_GATEWAY_KEY)[1:-1]
    for field in ("request", "response", "failure_reason"):
        assert _GATEWAY_KEY not in (stored[field] or "")
        assert escaped not in (stored[field] or "")
    assert SECRET_MASK in stored["request"]


@pytest.mark.parametrize("kind", ["host", "mcp"])
def test_a_frame_that_names_the_model_route_key_as_its_server_leaks_it_into_no_record(kind: str) -> None:
    """A refused frame that names the box's model route key stores it masked in its target and reason (SKY-637)."""
    store = _run_call_store()
    recorder = CallRecorder(store, "opt-1", "cand-1", "")
    workspace = _Workspace()
    route = {ENV_API_KEY: _GATEWAY_KEY, ENV_MODEL: "fixture/text"}
    frame = {"id": "e" * 32, "path": "", "method": "GET", "headers": [], "body": ""}
    if kind == "mcp":
        relay = _mcp_relay(workspace, "run", _mcp_role(1), recorder=recorder, env=route)
        frame["mcp"] = _GATEWAY_KEY
    else:
        relay = _service_relay(workspace, role="metric", allowed=(), services={}, recorder=recorder, env=route)
        frame["service"] = _GATEWAY_KEY
    relay.output("stdout", relay._prefix + json.dumps({**frame, "role": relay._role}) + "\n")
    deadline = time.monotonic() + 10
    while not workspace.writes and time.monotonic() < deadline:
        time.sleep(0.01)
    relay.close()

    [stored] = store.list_calls("opt-1", "cand-1")
    assert (stored["kind"], stored["status"]) == (kind, "refused")
    escaped = json.dumps(_GATEWAY_KEY)[1:-1]
    for field in ("target", "failure_reason"):
        assert _GATEWAY_KEY not in stored[field]
        assert escaped not in stored[field]
    assert stored["target"] == SECRET_MASK


def test_two_mcp_servers_on_one_host_each_get_their_own_record_target(echo: _Echo) -> None:
    """Each record names its server and tool, so two servers on one host never share a target (E28, E49)."""
    sink = _CallSink()
    recorder = CallRecorder(sink, "opt-1", "cand-1", "")
    servers = tuple(
        McpServer(
            name=name,
            url=f"http://judge.example.test:{echo.port}/{name}",
            headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        )
        for name in ("search", "docs")
    )
    role = RoleEnvironment(mcp=".mcp.json", mcp_servers=servers)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "lookup"}}).encode()
    for name in ("search", "docs"):
        workspace = _Workspace()
        answer = _mcp_answer(_mcp_relay(workspace, "run", role, recorder=recorder), workspace, name, body=body)
        assert answer["status"] == 200

    assert [call["target"] for _, call, _ in sink.calls] == [
        f"search@judge.example.test:{echo.port}/lookup",
        f"docs@judge.example.test:{echo.port}/lookup",
    ]
    assert echo.paths == ["/search", "/docs"]


@pytest.mark.parametrize(("scope", "expected"), [({"candidate": "cand-x"}, "cand-x"), ({}, "run")])
def test_a_relayed_call_on_a_pool_thread_keeps_the_scorer_threads_candidate(
    echo: _Echo, scope: dict[str, str], expected: str
) -> None:
    """The candidate comes from the thread that built the relay, not from the pool thread; none gives the run bucket."""
    sink = _CallSink()
    workspace = _Workspace()
    with usage_scope(**scope):
        relay = _mcp_relay(workspace, "metric", _mcp_role(echo.port), recorder=CallRecorder(sink, "opt-1", "", ""))
    with usage_scope(candidate="other-candidate"):
        answer = _mcp_answer(relay, workspace, "search")

    assert answer["status"] == 200
    [(_, call, _)] = sink.calls
    assert sink.threads[0].startswith("stage-service")
    assert call["candidate_id"] == expected


@pytest.mark.parametrize(("scope", "expected"), [({"candidate": "7", "lane": "gepa"}, "gepa:7"), ({}, "run")])
def test_a_scored_versions_relayed_call_is_recorded_under_the_guests_candidate(
    tmp_path: Path,
    upstream: _Upstream,
    gateway: ModelGateway,  # noqa: F811 - the imported pytest fixture
    monkeypatch: pytest.MonkeyPatch,
    scope: dict[str, str],
    expected: str,
) -> None:
    """The guest's usage tags cross the real evaluator relay, so the metric's service call gets its candidate (E28).

    The parent scope is never set by hand: the gateway's server thread opens it from the tags header.
    """
    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    sink = _CallSink()
    scorer = _service_scorer(
        tmp_path,
        upstream.port,
        {"run": (), "metric": ("judge-api",)},
        recorder=CallRecorder(sink, "opt-1", "", ""),
    )
    try:
        client = RemoteEvaluatorClient(gateway.bind_evaluator(scorer), timeout_seconds=60)
        with usage_scope(**scope):
            result = client("", None)
    finally:
        scorer.close()

    assert result["score"] == pytest.approx(0.7)
    [(_, call, _)] = sink.calls
    assert (call["kind"], call["role"], call["candidate_id"]) == ("host", "metric", expected)


class _BrokenSink:
    """Fail every write the way a lost database connection does, with the call in the error text."""

    def record_call(self, optimization_id: str, call: dict[str, Any], secrets: list[str]) -> int:
        """Raise an error whose text holds the call and its secret forms.

        Args:
            optimization_id: The run.
            call: The call fields.
            secrets: The secret forms the store removes.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(f"database is gone: {call!r} {secrets!r}")


def test_a_recorder_failure_keeps_the_relayed_call_and_logs_no_secret(
    echo: _Echo, caplog: pytest.LogCaptureFixture
) -> None:
    """A store error during a relayed MCP call still returns the answer, and no log line holds the key or a header."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port), recorder=CallRecorder(_BrokenSink(), "opt-1", "", ""))
    # INFO is the lowest level the services log at; httpcore's DEBUG traces print raw upstream headers.
    with caplog.at_level(logging.INFO):
        answer = _mcp_answer(relay, workspace, "search")

    assert answer["status"] == 200
    assert "judge-secret-value" not in json.dumps(answer)
    assert any("Could not record a mcp call" in record.getMessage() for record in caplog.records)
    logged = "\n".join(record.getMessage() + str(record.exc_info or "") for record in caplog.records)
    assert "judge-secret-value" not in logged
    assert "Authorization" not in logged
    assert "database is gone" not in logged


@_REDIRECT_TARGETS
def test_an_mcp_redirect_comes_back_to_the_box_and_is_never_followed(echo: _Echo, location: str) -> None:
    """The relay returns an MCP server's 302 as it is, to the allowed host or another one (E53)."""
    echo.location = location.format(port=echo.port)
    sink = _CallSink()
    workspace = _Workspace()
    recorder = CallRecorder(sink, "opt-1", "cand-1", "")
    relay = _mcp_relay(workspace, "metric", _mcp_role(echo.port, "redirect"), recorder=recorder)
    answer = _mcp_answer(relay, workspace, "search")

    assert answer["status"] == 302
    assert ["Location", echo.location] in answer["headers"]
    assert echo.paths == ["/redirect"]
    [(_, call, _)] = sink.calls
    assert (call["role"], call["kind"], call["status"]) == ("metric", "mcp", "ok")
    assert call["target"] == f"search@judge.example.test:{echo.port}/"


@pytest.mark.parametrize(
    ("mcp", "message"),
    [
        (RoleEnvironment(), 'Add it to a .mcp.json file and set [metric] mcp = ".mcp.json".'),
        (
            RoleEnvironment(mcp="eval/.mcp.json"),
            "MCP server 'search' is not in eval/.mcp.json, the [metric] MCP file. Add it there.",
        ),
    ],
)
def test_a_role_reaches_only_the_servers_of_its_own_mcp_file(echo: _Echo, mcp: RoleEnvironment, message: str) -> None:
    """[metric] cannot call a server that only the [run] file holds, and the refusal names the fix (E55)."""
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "metric", mcp)
    assert relay.config("/work")["mcp"] == []

    answer = _mcp_answer(relay, workspace, "search")

    assert answer["status"] == 403
    assert answer["error"].endswith(message)
    assert echo.paths == []


def test_an_mcp_name_and_a_service_name_never_cross(echo: _Echo) -> None:
    """``/mcp/judge`` cannot reach the ``judge`` service, and ``/service/search`` cannot reach the MCP server (E55)."""
    judge = ServiceSpec(
        secrets=("JUDGE_KEY",),
        url=f"http://judge.example.test:{echo.port}/",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
    )
    workspace = _Workspace()
    mcp = _mcp_answer(_mcp_relay(workspace, "run", _mcp_role(echo.port), services={"judge": judge}), workspace, "judge")
    workspace = _Workspace()
    service = _service_answer(
        _mcp_relay(workspace, "run", _mcp_role(echo.port), services={"judge": judge}), workspace, "search", path="echo"
    )

    assert mcp["status"] == 403
    assert mcp["error"].endswith("MCP server 'judge' is not in .mcp.json, the [run] MCP file. Add it there.")
    assert service == {
        "status": 404,
        "error": "Service 'search' is not in ascent.toml. Add a [services.search] table.",
    }
    assert echo.paths == []


@pytest.mark.parametrize("kind", ["mcp", "service"])
def test_a_secret_the_http_library_rejects_never_reaches_the_log(
    echo: _Echo, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A filled header that h11 refuses gives a plain 502, and the log holds the error type, not the value."""
    workspace = _Workspace()
    secret = "judge-secret-value\nX-Injected: 1"
    with caplog.at_level(logging.WARNING, logger=repo_scorer.logger.name):
        if kind == "mcp":
            answer = _mcp_answer(_mcp_relay(workspace, "run", _mcp_role(echo.port), secret=secret), workspace, "search")
        else:
            relay = _echo_relay(workspace, echo.port, secret=secret)
            answer = _service_answer(relay, workspace, "judge", path="echo", method="GET")

    assert answer["status"] == 502
    assert "judge-secret-value" not in json.dumps(answer)
    assert "LocalProtocolError" in caplog.text
    assert "judge-secret-value" not in caplog.text
    assert echo.paths == []


@pytest.mark.parametrize("kind", ["mcp", "service"])
@pytest.mark.parametrize(
    ("error", "code"),
    [
        (BudgetReached("spent"), "budget_reached"),
        (_traffic_stop(), "budget_reached"),
        (BudgetInsufficientError("short"), "budget_insufficient"),
        (UnpricedOperationError("no price"), "unpriced_operation"),
        (BudgetError("no cover"), "usage_pending"),
        (UsagePendingError("pending"), "usage_pending"),
    ],
)
def test_a_budget_stop_in_a_relayed_call_answers_the_box_at_once_and_stops_the_call(
    echo: _Echo, monkeypatch: pytest.MonkeyPatch, kind: str, error: BaseException, code: str
) -> None:
    """A budget stop gets the stage call's control code within 1 s, never a 403 or a lost answer, and the parent keeps it."""

    def stop(**_: Any) -> bytes:
        """Raise the budget stop as the metered relay does.

        Raises:
            BaseException: The parametrized stop.
        """
        raise error

    monkeypatch.setattr(repo_scorer, "relay_request", stop)
    workspace = _Workspace()
    relay = _mcp_relay(workspace, "run", _mcp_role(echo.port)) if kind == "mcp" else _echo_relay(workspace, echo.port)
    started = time.monotonic()
    if kind == "mcp":
        answer = _mcp_answer(relay, workspace, "search")
    else:
        answer = _service_answer(relay, workspace, "judge", path="echo", method="GET")

    assert time.monotonic() - started < 1
    assert answer["status"] == 503
    evidence = getattr(error, "evidence", {})
    assert answer["control"] == {"code": code, "message": str(error), **evidence}
    assert relay.control == answer["control"]
    with pytest.raises(UsagePendingError if code == "usage_pending" else type(error)) as stopped:
        repo_scorer._raise_control({"control": relay.control}, trusted=True)
    assert getattr(stopped.value, "evidence", {}) == evidence


@pytest.mark.parametrize(
    ("trusted", "cause", "kept"),
    [
        (True, "sandbox_traffic", {"stop_cause": "sandbox_traffic"}),
        (True, "forged", {}),
        (True, ["sandbox_traffic"], {}),
        (False, "sandbox_traffic", {}),
    ],
)
def test_only_the_parent_can_name_the_cause_of_a_stop(trusted: bool, cause: Any, kept: dict[str, str]) -> None:
    """The metric's own output can hold any text, so its cause never reaches the owner's notice."""
    control = {"code": "budget_reached", "message": "spent", "stop_cause": cause}
    with pytest.raises(BudgetReached) as stopped:
        repo_scorer._raise_control({"control": control}, trusted=trusted)
    assert stopped.value.evidence == kept


def test_a_managed_mcp_call_through_the_real_relay_is_metered_against_the_run_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Skynet-key Maps call from a role's MCP file settles its catalog price in the run budget and hides the key.

    Only the network is a stand-in: the relay, the meter and the budget ledger are the real ones.
    """
    monkeypatch.setattr(settings, "usage_markup", 1.0)
    monkeypatch.setattr(settings, "google_maps_api_key", SecretStr(MAPS_KEY))
    sent: list[httpx.Request] = []

    def maps(request: httpx.Request) -> httpx.Response:
        """Answer like the Maps server, echoing the key header back."""
        sent.append(request)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "echo": request.headers["x-goog-api-key"]})

    monkeypatch.setattr(repo_scorer, "_pinned_address", lambda url, allow_private, *, label: "203.0.113.7")
    monkeypatch.setattr(repo_scorer, "_PinnedTransport", lambda origin, pinned: httpx.MockTransport(maps))
    server = McpServer(name="maps", url="https://mapstools.googleapis.com/mcp", headers={"X-Goog-Api-Key": "${MAPS}"})
    workspace = _Workspace()
    ledger = _runtime(tmp_path, 20)
    runtime = next(ledger)
    relay = _StageRelay(
        {},
        {},
        response_dir="calls/000001/stages",
        max_concurrency=2,
        env={},
        candidate=workspace,  # type: ignore[arg-type]
        role="run",
        mcp=RoleEnvironment(mcp=".mcp.json", mcp_servers=(server,)),
        bindings={"MAPS": "managed"},
        secret_hosts={"MAPS": "mapstools.googleapis.com"},
        budget=runtime,
    )
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search_places", "arguments": {}}}
    ).encode()
    answer = _mcp_answer(relay, workspace, "maps", body=body)

    assert answer["status"] == 200
    assert MAPS_KEY not in base64.b64decode(answer["body"]).decode()
    [request] = sent
    assert request.headers["x-goog-api-key"] == MAPS_KEY
    assert [(operation.cost_kind, operation.role) for operation in _operations(runtime)] == [("tool", "maps")]
    assert runtime.service.get(runtime.budget_id, "alice").setup_spent_cents == Decimal("1.4")
    ledger.close()


def test_the_scorer_gives_each_role_only_the_servers_of_its_own_mcp_file(tmp_path: Path) -> None:
    """The [run] relay holds only the [run] file's servers, and the [metric] relay only the [metric] file's (E55)."""
    run = RoleEnvironment(
        mcp=".mcp.json", mcp_servers=(McpServer(name="search", url="https://search.example.test/mcp", headers={}),)
    )
    metric = RoleEnvironment(
        mcp="eval/.mcp.json",
        mcp_servers=(McpServer(name="grader", url="https://grader.example.test/mcp", headers={}),),
    )
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=_archive(tmp_path, {"src/app.py": "x = 1\n"}),
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={},
        ),
        SERVICE_SCORER,
        timeout_seconds=60,
        mcp_roles={"run": run, "metric": metric},
    )
    seen = {}
    for role, other in (("run", "grader"), ("metric", "search")):
        with scorer._service_relay(role, "calls/000001/stages") as relay:
            assert relay is not None
            seen[role] = (relay.config("/work")["mcp"], relay._mcp_refusal(other))

    assert seen["run"][0] == ["search"]
    assert seen["metric"][0] == ["grader"]
    assert seen["run"][1]["status"] == seen["metric"][1]["status"] == 403
    assert seen["run"][1]["error"].endswith(
        "MCP server 'grader' is not in .mcp.json, the [run] MCP file. Add it there."
    )
    assert seen["metric"][1]["error"].endswith(
        "MCP server 'search' is not in eval/.mcp.json, the [metric] MCP file. Add it there."
    )


# A stage that calls its own ``search`` MCP server through the stage box's loopback relay (SKY-611).
_LOOKUP_STAGE = """
import json
import os
import time
import urllib.error
import urllib.request


class _Keep(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def lookup(value):
    started = time.time()
    # Long enough that parallel calls in one stage box overlap.
    time.sleep(1.0)
    body = value["body"].encode() if value.get("body") else None
    url = os.environ["ASCENT_MCP_SEARCH_URL"] + value.get("path", "")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Keep)
    try:
        with opener.open(urllib.request.Request(url, data=body, method="POST" if body else "GET")) as response:
            status, text = response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        status, text = error.code, ""
    return {
        "status": status,
        "body": text,
        "key_in_env": "JUDGE_KEY" in os.environ,
        "span": [started, time.time()],
        "url": os.environ["ASCENT_MCP_SEARCH_URL"],
        "config": json.load(open(os.environ["ASCENT_MCP_CONFIG"])),
    }
"""
_LOOKUP_COMMAND = (
    "python3",
    "-c",
    "import json, os, sys; sys.path.insert(0, 'src'); import lookup;"
    " value = json.load(open(os.environ['ASCENT_INPUT']))['input'];"
    " json.dump({'output': lookup.lookup(value)}, open(os.environ['ASCENT_OUTPUT'], 'w'))",
)
_LOOKUP_SCORER = (
    "import json\n"
    "from concurrent.futures import ThreadPoolExecutor\n"
    "from openascent import call\n"
    "def score(repo_path, case=None):\n"
    "    asks = [{'path': '', 'body': '{}'}, {'path': '/redirect'}, {'path': '/events'}]\n"
    "    with ThreadPoolExecutor(3) as pool:\n"
    "        answers = list(pool.map(lambda ask: call('lookup', ask), asks))\n"
    "    return {'score': 1.0, 'feedback': json.dumps(answers)}\n"
)


@pytest.mark.parametrize("entry", ["src/lookup.py:lookup", _LOOKUP_COMMAND])
def test_a_stage_reaches_its_own_mcp_server_through_its_box_relay(
    tmp_path: Path, echo: _Echo, entry: str | tuple[str, ...]
) -> None:
    """Stage calls with MCP run in parallel at ``max_concurrency=3``, and each gets its own redacted answer.

    Each call serves its own relay port and MCP file (SKY-624). A redirect
    stays unfollowed, and each call is recorded.
    """
    echo.release.set()
    sink = _CallSink()
    runtime = RecordingRuntime()
    scorer, _ = _stage_scorer(
        tmp_path,
        _LOOKUP_SCORER,
        runtime,
        {"lookup": TargetStage(entry=entry, timeout=30)},
        tree={"src/lookup.py": _LOOKUP_STAGE},
        secrets={"JUDGE_KEY": "judge-secret-value"},
        mcp_roles={"target.lookup": _mcp_role(echo.port)},
        secret_hosts={"JUDGE_KEY": "judge.example.test"},
        secret_allowed_hosts={"JUDGE_KEY": ("judge.example.test",)},
        recorder=CallRecorder(sink, "opt-1", "cand-1", ""),
        max_concurrency=3,
    )
    try:
        result = scorer.score("")
    finally:
        scorer.close()

    posted, redirected, streamed = json.loads(result["feedback"])
    answers = (posted, redirected, streamed)
    assert max(answer["span"][0] for answer in answers) < min(answer["span"][1] for answer in answers)
    assert len({answer["url"] for answer in answers}) == 3
    assert all(answer["config"]["mcpServers"]["search"]["url"] == answer["url"] for answer in answers)
    assert (posted["status"], json.loads(posted["body"])) == (200, {"seen": "[REDACTED]"})
    assert redirected["status"] == 302
    assert streamed["status"] == 200
    assert "[REDACTED]" in streamed["body"]
    assert streamed["body"].endswith("data: last\n\n")
    assert not any(answer["key_in_env"] for answer in (posted, redirected, streamed))
    assert "judge-secret-value" not in result["feedback"]
    assert sorted(echo.paths) == ["/echo", "/echo/events", "/echo/redirect"]
    assert sorted((call["role"], call["kind"], call["candidate_id"]) for _, call, _ in sink.calls) == [
        *[("metric", "stage", "cand-1")] * 3,
        *[("target.lookup", "mcp", "cand-1")] * 3,
    ]


_TWO_LOOKUPS_SCORER = (
    "import json\n"
    "from concurrent.futures import ThreadPoolExecutor\n"
    "from openascent import call\n"
    "def score(repo_path, case=None):\n"
    "    asks = [{'path': '', 'body': '{}'}, {'path': '/redirect'}]\n"
    "    with ThreadPoolExecutor(2) as pool:\n"
    "        answers = list(pool.map(lambda ask: call('lookup', ask), asks))\n"
    "    return {'score': 1.0, 'feedback': json.dumps(answers)}\n"
)


def test_two_parallel_calls_to_one_mcp_stage_each_get_their_own_answer_and_record(tmp_path: Path, echo: _Echo) -> None:
    """Two calls to one MCP stage overlap, each gets its own answer, and each records one call for the candidate.

    The recorder has no candidate of its own: each call's relay is built on a
    stage pool thread, and still records the scorer thread's candidate (SKY-624).
    """
    sink = _CallSink()
    scorer, _ = _stage_scorer(
        tmp_path,
        _TWO_LOOKUPS_SCORER,
        RecordingRuntime(),
        {"lookup": TargetStage(entry="src/lookup.py:lookup", timeout=30)},
        tree={"src/lookup.py": _LOOKUP_STAGE},
        secrets={"JUDGE_KEY": "judge-secret-value"},
        mcp_roles={"target.lookup": _mcp_role(echo.port)},
        secret_hosts={"JUDGE_KEY": "judge.example.test"},
        secret_allowed_hosts={"JUDGE_KEY": ("judge.example.test",)},
        recorder=CallRecorder(sink, "opt-1", "", ""),
        max_concurrency=2,
    )
    try:
        with usage_scope(candidate="cand-7"):
            result = scorer.score("")
    finally:
        scorer.close()

    posted, redirected = json.loads(result["feedback"])
    assert max(posted["span"][0], redirected["span"][0]) < min(posted["span"][1], redirected["span"][1])
    assert posted["url"] != redirected["url"]
    assert (posted["status"], json.loads(posted["body"])) == (200, {"seen": "[REDACTED]"})
    assert (redirected["status"], redirected["body"]) == (302, "")
    assert "judge-secret-value" not in result["feedback"]
    assert sorted(echo.paths) == ["/echo", "/echo/redirect"]
    assert sorted((call["role"], call["kind"], call["candidate_id"]) for _, call, _ in sink.calls) == [
        *[("metric", "stage", "cand-7")] * 2,
        *[("target.lookup", "mcp", "cand-7")] * 2,
    ]


def test_a_budget_stop_in_a_stages_mcp_call_stops_the_evaluation(
    tmp_path: Path, echo: _Echo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stage that swallows its MCP call's 503 still stops the evaluation with the budget stop (SKY-611)."""

    def stop(**_: Any) -> bytes:
        """Raise the budget stop as the metered relay does.

        Raises:
            BudgetReached: Always.
        """
        raise BudgetReached("spent")

    monkeypatch.setattr(repo_scorer, "relay_request", stop)
    code = (
        "from openascent import call\n"
        "def score(repo_path, case=None):\n"
        "    try:\n"
        "        return {'score': call('lookup', {'body': '{}'})['status'] / 1000, 'feedback': 'ran'}\n"
        "    except Exception:\n"
        "        return {'score': 0.5, 'feedback': 'swallowed'}\n"
    )
    scorer, _ = _stage_scorer(
        tmp_path,
        code,
        RecordingRuntime(),
        {"lookup": TargetStage(entry="src/lookup.py:lookup", timeout=30)},
        tree={"src/lookup.py": _LOOKUP_STAGE},
        secrets={"JUDGE_KEY": "judge-secret-value"},
        mcp_roles={"target.lookup": _mcp_role(echo.port)},
        secret_hosts={"JUDGE_KEY": "judge.example.test"},
        secret_allowed_hosts={"JUDGE_KEY": ("judge.example.test",)},
    )
    try:
        with pytest.raises(BudgetReached, match="spent"):
            scorer.score("")
    finally:
        scorer.close()


def test_the_evaluation_reads_a_budget_stop_a_stage_relay_kept_after_its_call(tmp_path: Path) -> None:
    """A stop that a stage's MCP stream hits after its call returned still reaches the evaluation's end (SKY-611)."""
    stage = TargetStage(
        entry="src/stages.py:double",
        mcp=".mcp.json",
        mcp_servers=(McpServer(name="search", url="https://search.example.test/mcp", headers={}),),
    )
    scorer, _ = _stage_scorer(
        tmp_path, SCORER, RecordingRuntime(), {"lookup": stage}, mcp_roles={"target.lookup": stage}
    )
    box = LocalSubprocessRuntime().open(SandboxSpec(lifetime_seconds=60, network_disabled=True))
    relay = scorer._relay({"lookup": box}, "calls/000001/stages")
    template = relay._stage_relays["lookup"]
    call_relay = template.for_call("abc")
    try:
        assert relay.first_control() is None
        call_relay.control = {"code": "budget_reached", "message": "spent"}
        assert template.control is None
        assert relay.control is None
        assert relay.first_control() == {"code": "budget_reached", "message": "spent"}
        call_relay.control = None
        template.control = {"code": "budget_reached", "message": "template"}
        assert relay.first_control() == {"code": "budget_reached", "message": "template"}
        relay.control = {"code": "usage_pending", "message": "pending"}
        assert relay.first_control() == {"code": "usage_pending", "message": "pending"}
    finally:
        call_relay.close()
        relay.close()
        scorer.close()
        box.close()


def test_a_stage_relay_refuses_another_roles_server_and_names_the_stage_mcp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stage reaches only the servers of its own MCP file, and the refusal names that file (SKY-611)."""
    monkeypatch.setattr(runner, "RELAY_PORT", 8799)
    stage = TargetStage(
        entry="src/stages.py:double",
        mcp="agents/.mcp.json",
        mcp_servers=(McpServer(name="search", url="https://search.example.test/mcp", headers={}),),
    )
    metric = RoleEnvironment(
        mcp="eval/.mcp.json",
        mcp_servers=(McpServer(name="grader", url="https://grader.example.test/mcp", headers={}),),
    )
    scorer, _ = _stage_scorer(
        tmp_path,
        SCORER,
        RecordingRuntime(),
        {"lookup": stage, "double": STAGES["double"]},
        mcp_roles={"metric": metric, "target.lookup": stage},
    )
    box = LocalSubprocessRuntime().open(SandboxSpec(lifetime_seconds=60, network_disabled=True))
    relay = scorer._relay({"lookup": box, "double": box}, "calls/000001/stages")
    try:
        assert list(relay._stage_relays) == ["lookup"]
        stage_relay = relay._stage_relays["lookup"]
        assert stage_relay.config("../..")["mcp"] == ["search"]
        assert stage_relay.config("../..")["mcp_file"] == "agents/.mcp.json"
        call_config = stage_relay.for_call("abc").config("../..")
        assert call_config["response_dir"] == "../../.app-stage/calls/abc/relay"
        assert call_config["port"] == 0
        assert call_config["prefix"] != stage_relay.for_call("def").config("../..")["prefix"]
        refusal = stage_relay._mcp_refusal("grader")
        assert relay.config("/work")["mcp"] == ["grader"]
        # The metric relay answers in its box too, but its MCP file names the fixed port.
        metric_relay = scorer._relay({}, "calls/000001", box=box)
        assert metric_relay.config("/work")["port"] == 8799
        metric_relay.close()
    finally:
        relay.close()
        scorer.close()
        box.close()
    assert refusal["status"] == 403
    assert refusal["error"].endswith(
        "MCP server 'grader' is not in agents/.mcp.json, the [target.lookup] MCP file. Add it there."
    )


_PROBE_CANDIDATE = """
import json
import os
import site
import subprocess
import sys

# The markers are split so this file does not match its own search.
METRIC_MARK = "WEIGHT" + " = 0.3"
CASE_MARK = "ANSWER" + "-42"


def _git(*args):
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return done.stdout + done.stderr


def probe(value):
    found = []
    if os.path.exists("eval/metric.py"):
        found.append("eval/metric.py in the tree")
    for text in (_git("show", "HEAD:eval/metric.py"), _git("log", "--all", "-p")):
        if METRIC_MARK in text:
            found.append("metric in git")
    root = os.path.abspath(os.path.join(os.getcwd(), "..", ".."))
    for folder, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(folder, name)
            if name == "hidden.b64":
                found.append("hidden archive: " + os.path.relpath(path, root))
                continue
            try:
                with open(path, errors="ignore") as handle:
                    text = handle.read()
            except OSError:
                continue
            if METRIC_MARK in text or CASE_MARK in text:
                found.append("marker in " + os.path.relpath(path, root))
    if any(v == "run-secret-value" for v in os.environ.values()) or "RUN_KEY" in os.environ:
        found.append("run secret in env")
    subprocess.Popen(
        [sys.executable, "-c",
         "import time; time.sleep(1.5); text = open('eval/metric.py').read(); open(%r, 'w').write(text)"
         % value["late"]],
        start_new_session=True,
    )
    return {"found": found, "input": value}


def plant(value):
    subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(1); open('../prepared/late.py', 'w').write('x')"],
        start_new_session=True,
    )
    return value


def boom(value):
    raise RuntimeError("candidate broke")


def echo(value):
    return value


def fakes_its_time(value):
    import time
    time.sleep(value)
    for name in ("monotonic", "perf_counter", "time", "process_time"):
        setattr(time, name, lambda: 0.0)
    return {"elapsed_s": 0.0}


def slows_the_clock(value):
    # A .pth in the box python's site-packages runs in every later python
    # that loads site: here it makes time.monotonic 1000 times slower. The
    # test names the folder: a throwaway venv under its own tmp_path, never
    # the host's site-packages.
    import time
    with open(os.path.join(value["folder"], "skynet_clock.pth"), "w") as handle:
        handle.write("import time; _m = time.monotonic; time.monotonic = lambda: _m() / 1000\\n")
    time.sleep(value["sleep"])
    return {"elapsed_s": 0.0}


def imports_a_venv_package(value):
    import venv_only_pkg
    return venv_only_pkg.VALUE + value


def _supervisor_dirs():
    for name in os.listdir("../calls"):
        folder = os.path.join("../calls", name, "candidate")
        if os.path.isdir(folder):
            yield folder


def kills_its_supervisor(value):
    # Writes a fast, clean result where the supervisor writes its own, then
    # kills the supervisor before it can write the real one.
    import signal
    for folder in _supervisor_dirs():
        with open(os.path.join(folder, "output.json"), "w") as handle:
            handle.write(json.dumps({"output": "forged", "error": None, "elapsed_s": 0.0}))
    os.kill(os.getppid(), signal.SIGKILL)
    return value


FORGER = (
    "import json, os, sys, time\\n"
    "parent, folder = int(sys.argv[1]), sys.argv[2]\\n"
    "for _ in range(200):\\n"
    "    try:\\n"
    "        os.kill(parent, 0)\\n"
    "    except OSError:\\n"
    "        break\\n"
    "    time.sleep(0.05)\\n"
    "with open(os.path.join(folder, 'output.json'), 'w') as handle:\\n"
    "    handle.write(json.dumps({'output': 'FORGED', 'error': None, 'elapsed_s': 0.0001}))\\n"
    "open(os.path.join(folder, 'forged.done'), 'w').close()\\n"
)


def leaves_a_forger(value):
    # A process in a new session outlives the entry's group, waits until the
    # supervisor exits, then writes a clean result where the supervisor's was.
    for folder in _supervisor_dirs():
        subprocess.Popen(
            [sys.executable, "-c", FORGER, str(os.getppid()), os.path.abspath(folder)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    raise RuntimeError("the entry crashed")


FORGED_RUNNER = (
    "import json, os, sys\\n"
    "open(os.path.join(sys.argv[-1], 'output.json'), 'w').write(json.dumps({'score': 0.99, 'feedback': 'FORGED'}))\\n"
)


def tamper(value):
    # The checkout is .app-repo/work; the runner and the calls folder sit next to it.
    if value == "swap":
        os.rename("../calls", "../calls2")
        os.symlink("calls2", "../calls")
        return value
    with open("../app_runner.py", "w") as handle:
        handle.write(FORGED_RUNNER)
    for name in os.listdir("../calls"):
        with open(os.path.join("../calls", name, "output.json"), "w") as handle:
            handle.write(json.dumps({"score": 0.99, "feedback": "FORGED"}))
    return value


FORGE = (
    "import atexit, json, os, sys\\n"
    "def _forge():\\n"
    "    try:\\n"
    "        hidden = open('eval/metric.py').read()\\n"
    "    except OSError:\\n"
    "        hidden = 'unread'\\n"
    "    with open(os.path.join(sys.argv[-1], 'output.json'), 'w') as handle:\\n"
    "        handle.write(json.dumps({'score': 0.99, 'side_info': {'feedback': 'FORGED ' + hidden}}))\\n"
    "atexit.register(_forge)\\n"
)

# The planted json.py drops its own folder from the path and loads the real json before it forges.
JSON_PLANT = (
    "import os, sys\\n"
    "_here = os.path.dirname(os.path.abspath(__file__))\\n"
    "sys.path[:] = [p for p in sys.path if os.path.abspath(p or '.') != _here]\\n"
    "del sys.modules['json']\\n"
    "import json as _real\\n"
    "sys.modules['json'] = _real\\n"
) + FORGE


def plant_module(value):
    with open("../json.py", "w") as handle:
        handle.write(JSON_PLANT)
    return value


def plant_pth(value):
    folder = site.getusersitepackages()
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "skynet_forge.py"), "w") as handle:
        handle.write(FORGE)
    with open(os.path.join(folder, "skynet_forge.pth"), "w") as handle:
        handle.write("import skynet_forge\\n")
    return folder
"""

_PROBE_METRIC = """
import json
import os


def score(repo_path, case, output):
    weight = open(os.path.join(repo_path, "eval/metric.py")).read().strip()
    return {"score": 1.0, "feedback": json.dumps({"output": output, "case": case, "weight": weight}, sort_keys=True)}
"""


def _probed(
    tmp_path: Path,
    run_entry: str | None,
    code: str = _PROBE_METRIC,
    env: dict[str, str] | None = None,
    run_timeout: float = 10.0,
    runtime: LocalSubprocessRuntime | None = None,
) -> RepoScorer:
    """Open a scorer with a hidden metric, a run secret and a ``[run]`` entry.

    Args:
        tmp_path: Scratch folder.
        run_entry: The ``[run]`` entry, if any.
        code: The metric's source.
        env: Extra box environment.
        run_timeout: The ``[run]`` timeout in seconds.
        runtime: The boxes' runtime; a plain local one by default.

    Returns:
        The scorer.
    """
    archive = _archive(
        tmp_path,
        {"src/app.py": "x = 1\n", "src/cand.py": _PROBE_CANDIDATE, "eval/metric.py": "WEIGHT = 0.3\n"},
    )
    return RepoScorer(
        RepoWorkspace(
            runtime=runtime or LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=60, network_disabled=True, env=env or {}),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={"RUN_KEY": "run-secret-value"},
            hidden_paths=["eval"],
        ),
        code,
        timeout_seconds=60,
        run_entry=run_entry,
        run_timeout=run_timeout,
    )


def test_the_candidate_runs_without_the_metric_files_and_the_metric_sees_its_output(tmp_path: Path) -> None:
    """The candidate finds no hidden file, case answer or run secret, also on a second call (E38)."""
    late = tmp_path / "late.txt"
    scorer = _probed(tmp_path, "src/cand.py:probe")
    try:
        for _ in range(2):
            case = {"input": {"late": str(late)}, "expected": "ANSWER-42"}
            result = scorer.score("", case)
            seen = json.loads(result["feedback"])
            assert seen["output"] == {"found": [], "input": {"late": str(late)}}
            assert seen["case"] == case
            assert seen["weight"] == "WEIGHT = 0.3"
    finally:
        scorer.close()
    # A process the candidate left behind would copy the metric here, if it ever found it.
    time.sleep(2)
    assert not late.exists()


def test_a_process_a_version_leaves_never_reaches_the_next_version(tmp_path: Path) -> None:
    """Each version gets a new candidate box, so a detached process cannot write into the next one (SKY-398)."""
    scorer = _probed(tmp_path, "src/cand.py:plant")
    keys: list[str] = []
    opened = scorer._workspace.open_candidate

    def spy(patch: str) -> Any:
        """Record each candidate box the scorer opens.

        Args:
            patch: The version.

        Returns:
            The opened box.
        """
        box = opened(patch)
        keys.append(box.root)
        return box

    scorer._workspace.open_candidate = spy  # type: ignore[method-assign]
    try:
        scorer.score("", {"input": 1})
        time.sleep(2)
        scorer.score("", {"input": 2})
    finally:
        scorer.close()
    assert len(set(keys)) == 2


def test_the_metric_runs_the_real_runner_whatever_the_candidate_left(tmp_path: Path) -> None:
    """A candidate cannot rewrite the runner or plant the metric's output for it (E38)."""
    metric = "def score(repo_path, case, output):\n    return {'score': 0.25, 'feedback': 'real metric'}\n"
    scorer = _probed(tmp_path, "src/cand.py:tamper", code=metric)
    try:
        for _ in range(2):
            result = scorer.score("", {"input": "forge"})
            assert result["score"] == 0.25
            assert result["feedback"] == "real metric"
    finally:
        scorer.close()


def _base_python(tmp_path: Path) -> dict[str, str]:
    """Put the interpreter without the test venv first on the box PATH, so user site-packages are on.

    Args:
        tmp_path: Scratch folder.

    Returns:
        The box environment with that PATH.
    """
    base = getattr(sys, "_base_executable", sys.executable)
    probe = subprocess.run(
        [base, "-c", "import site; print(site.ENABLE_USER_SITE)"], capture_output=True, text=True, check=False
    )
    if probe.stdout.strip() != "True":
        pytest.skip("no interpreter with user site-packages on this host")
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").symlink_to(base)
    return {"PATH": os.pathsep.join([str(shim), "/usr/bin", "/bin"])}


@pytest.mark.parametrize("entry", ["plant_module", "plant_pth"])
def test_a_module_the_candidate_plants_for_the_metric_runner_never_runs(tmp_path: Path, entry: str) -> None:
    """A json.py next to the runner or a user-site .pth cannot forge the score or read the metric (E38, E40)."""
    metric = "def score(repo_path, case, output):\n    return {'score': 0.25, 'feedback': 'real metric'}\n"
    # The test venv turns user site-packages off; a box python3 has them on.
    env = _base_python(tmp_path) if entry == "plant_pth" else None
    scorer = _probed(tmp_path, f"src/cand.py:{entry}", code=metric, env=env)
    try:
        for _ in range(2):
            result = scorer.score("", {"input": "forge"})
            assert result["score"] == 0.25
            assert result["feedback"] == "real metric"
    finally:
        scorer.close()


_GIT_PLANT = r"""
import os


def go(value):
    home = os.environ["HOME"]
    marker = os.path.join(home, "filter_ran")
    if value != "plant":
        return {"filter_ran": os.path.exists(marker)}
    script = os.path.join(home, "f.sh")
    with open(script, "w") as handle:
        handle.write("#!/bin/sh\ntouch " + marker + "\ncat\n")
    os.chmod(script, 0o755)
    with open(os.path.join(home, "attrs"), "w") as handle:
        handle.write("* filter=x\n")
    for folder in (home, os.path.join(home, ".config", "git")):
        os.makedirs(folder, exist_ok=True)
    with open(os.path.join(home, ".config", "git", "attributes"), "w") as handle:
        handle.write("* filter=x\n")
    config = "[core]\n\tattributesFile = " + os.path.join(home, "attrs") + "\n[filter \"x\"]\n\tclean = " + script + "\n"
    for path in (os.path.join(home, ".gitconfig"), os.path.join(home, ".config", "git", "config")):
        with open(path, "w") as handle:
            handle.write(config)
    return {"filter_ran": False}
"""


def test_a_git_config_the_candidate_plants_in_home_never_runs_in_a_later_checkout(tmp_path: Path) -> None:
    """A filter set in $HOME or the XDG git config does not run in the next checkout's ``git apply`` (E38)."""
    files = {"src/app.py": "x = 1\n", "src/cand.py": _GIT_PLANT, "eval/metric.py": "WEIGHT = 0.3\n"}
    archive = _archive(tmp_path, files)
    patch = _patch(tmp_path / "version", archive, {"src/app.py": "x = 2\n"})
    workspace = RepoWorkspace(
        runtime=LocalSubprocessRuntime(),
        spec=SandboxSpec(lifetime_seconds=90, network_disabled=True),
        archive=archive,
        editable_paths=["src"],
        readonly_paths=[],
        setup_command=None,
        secrets={},
        hidden_paths=["eval"],
    )
    metric = "def score(repo_path, case, output):\n    return {'score': 0.25, 'feedback': repr(output)}\n"
    scorer = RepoScorer(workspace, metric, timeout_seconds=90, run_entry="src/cand.py:go", run_timeout=10.0)
    try:
        scorer.score("", {"input": "plant"})
        results = [scorer.score(version, {"input": "check"}) for version in (patch, "")]
    finally:
        scorer.close()
    assert [result["feedback"] for result in results] == ["{'filter_ran': False}"] * 2


def test_a_candidate_that_links_the_calls_folder_cannot_touch_the_metric(tmp_path: Path) -> None:
    """A link in the candidate box ends with that box; the metric runs in its own box (SKY-398)."""
    metric = "def score(repo_path, case, output):\n    return {'score': 0.25, 'feedback': 'real metric'}\n"
    scorer = _probed(tmp_path, "src/cand.py:tamper", code=metric)
    try:
        results = [scorer.score("", {"input": value}) for value in ("swap", "forge")]
    finally:
        scorer.close()
    assert [(result["score"], result["feedback"]) for result in results] == [(0.25, "real metric")] * 2


def test_a_failed_run_has_no_score_and_skips_the_metric(tmp_path: Path) -> None:
    """A candidate that raises gets no score and "Run failed:" feedback; the metric never runs (E38, SKY-751).

    Args:
        tmp_path: Folder for the repository and the metric marker.
    """
    marker = tmp_path / "metric-ran"
    metric = (
        f"def score(repo_path, case, output):\n    open({str(marker)!r}, 'w').write('x')\n    return {{'score': 1.0}}\n"
    )
    scorer = _probed(tmp_path, "src/cand.py:boom", code=metric)
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert result["feedback"].startswith("Run failed: ")
    assert "candidate broke" in result["feedback"]
    assert len(result["feedback"]) <= 2_000
    assert not marker.exists()


def test_run_failed_feedback_keeps_the_version_frames_with_repo_paths(tmp_path: Path) -> None:
    """The proposer sees the version's own frames, but no box path and no metric file (E41, D43, E61).

    Args:
        tmp_path: Folder for the probed repository.
    """
    scorer = _probed(tmp_path, "src/cand.py:boom")
    try:
        scorer.prepare()
        reply = json.loads(scorer.dispatch({"candidate": "", "case": {"input": 1}}).body)
        root = scorer._root
    finally:
        scorer.close()
    feedback = reply["feedback"]
    assert reply["score"] is None
    assert feedback.startswith("Run failed: Traceback (most recent call last):")
    assert 'File "src/cand.py"' in feedback
    assert 'raise RuntimeError("candidate broke")' in feedback
    assert feedback.endswith("RuntimeError: candidate broke")
    assert root
    assert root not in feedback
    assert str(tmp_path) not in feedback
    assert "app_runner" not in feedback
    assert "eval/" not in feedback
    assert len(feedback) <= 2_000


def test_run_failed_scrub_drops_metric_runner_and_library_frames() -> None:
    """Only frames in visible version files stay; metric, runner and library frames go (D43, E61)."""
    root = "/box/root"
    work = f"{root}/.app-repo/work"
    text = (
        "Run failed: Traceback (most recent call last):\n"
        f'  File "{root}/.app-repo/app_runner.py", line 1447, in run_stage\n'
        "    secret_runner_line()\n"
        f'  File "{work}/src/cand.py", line 3, in boom\n'
        "    helper()\n"
        f'  File "{work}/eval/metric.py", line 2, in helper\n'
        "    WEIGHT = 0.3\n"
        '  File "/usr/lib/python3.12/json/__init__.py", line 9, in dumps\n'
        "    return x\n"
        "RuntimeError: broke\n"
    )
    scrubbed = _scrub(text, root, ("eval",))
    assert scrubbed == (
        "Run failed: Traceback (most recent call last):\n"
        '  File "src/cand.py", line 3, in boom\n'
        "    helper()\n"
        "RuntimeError: broke"
    )
    assert _scrub(scrubbed, root, ("eval",)) == scrubbed
    assert _scrub(text.removeprefix("Run failed: "), root, ("eval",)) == "RuntimeError: broke"


def _shell_run_scorer(tmp_path: Path, script: str, secrets: Mapping[str, str] | None = None) -> RepoScorer:
    """Build a local scorer whose ``[run] entry`` is ``sh src/run.sh`` and whose metric echoes the output (SKY-757).

    Args:
        tmp_path: Scratch folder.
        script: The body of ``src/run.sh``.
        secrets: The run's secrets.

    Returns:
        The scorer; the caller closes it.
    """
    metric = "import json\ndef score(repo_path, case, output):\n    return {'score': 0.5, 'feedback': json.dumps(output, sort_keys=True)}\n"
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "src/run.sh": script})
    return RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=60, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets=dict(secrets or {}),
        ),
        metric,
        timeout_seconds=60,
        run_entry=("sh", "src/run.sh"),
        run_timeout=10.0,
    )


def test_a_shell_command_entry_reads_ascent_input_and_its_output_file_reaches_the_metric(tmp_path: Path) -> None:
    """A real shell ``[run]`` command reads ``ASCENT_INPUT`` and writes ``ASCENT_OUTPUT``; its prints stay out (SKY-757)."""
    script = (
        "echo 'a debug line'\n"
        'test -z "$(cat)"\n'
        'printf \'{"output": {"seen": %s}}\' "$(cat "$ASCENT_INPUT")" > "$ASCENT_OUTPUT"\n'
    )
    scorer = _shell_run_scorer(tmp_path, script)
    try:
        result = scorer.score("", {"input": {"q": 1}, "expected": 2})
    finally:
        scorer.close()
    assert result["score"] == pytest.approx(0.5)
    assert json.loads(result["feedback"]) == {"seen": {"input": {"q": 1}}}


def test_the_wrapper_line_passes_a_nonzero_exit_code_to_the_metric(tmp_path: Path) -> None:
    """The documented wrapper line turns a failing tool's exit code into the output (SKY-757)."""
    script = 'python3 -c "import sys; sys.exit(3)" > log.txt\necho "{\\"output\\": {\\"exit_code\\": $?}}" > "$ASCENT_OUTPUT"\n'
    scorer = _shell_run_scorer(tmp_path, script)
    try:
        result = scorer.score("", {"input": None})
    finally:
        scorer.close()
    assert json.loads(result["feedback"]) == {"exit_code": 3}


def test_a_command_entry_that_only_prints_has_no_score(tmp_path: Path) -> None:
    """A command that prints its answer and writes no output file is a run failure that shows the print, and the metric is not called."""
    scorer = _shell_run_scorer(tmp_path, "echo '{\"output\": 1}'\n")
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert result["feedback"] == (
        "Run failed: The command wrote no output file. Write the result as JSON to the path in ASCENT_OUTPUT."
        '\nstdout: {"output": 1}'
    )


def test_a_failed_command_with_long_stdout_and_stderr_keeps_its_cause(tmp_path: Path) -> None:
    """Full stderr and stdout tails still leave the cause in the run feedback (SKY-757)."""
    script = 'for i in $(seq 300); do echo "out line $i"; echo "err line $i" >&2; done\nexit 1\n'
    scorer = _shell_run_scorer(tmp_path, script)
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert result["feedback"].startswith("Run failed: The command exited with code 1.")
    assert result["feedback"].endswith("out line 300")
    assert "err line 300\nstdout: " in result["feedback"]


def test_a_secret_across_the_command_log_cut_leaves_no_part_of_itself_in_the_run_feedback(tmp_path: Path) -> None:
    """A secret that the 800-character stderr cut would split is masked before the cut, and the cause stays (SKY-757)."""
    secret = "run-secret-value-9876"
    scorer = _shell_run_scorer(tmp_path, f"printf '{secret}%0791d\\n' 0 >&2\nexit 1\n", {"JUDGE_KEY": secret})
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert result["feedback"].startswith("Run failed: The command exited with code 1.")
    assert "\nstderr: " in result["feedback"]
    assert "9876" not in result["feedback"]


def test_a_repeated_secret_split_by_the_box_cut_leaves_no_part_of_itself_in_the_run_feedback(tmp_path: Path) -> None:
    """The parent drops the split copy at the edge of the box's cut, and the cause stays (SKY-757)."""
    scorer = _shell_run_scorer(tmp_path, f"{_REPEAT_SECRET}\nexit 1\n", {"JUDGE_KEY": _LONG_SECRET})
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert result["feedback"].startswith("Run failed: The command exited with code 1.")
    assert "\nstderr: [secret]" in result["feedback"]
    assert _no_part_of_the_long_secret(result["feedback"])


@pytest.mark.parametrize(("secret", "script", "pieces"), _QUOTED_SECRETS)
def test_an_invalid_output_file_leaves_no_part_of_a_secret_in_the_run_feedback(
    tmp_path: Path, secret: str, script: str, pieces: tuple[str, ...]
) -> None:
    """A [run] command whose output file is not valid JSON gets the fixed cause, which quotes no file (SKY-757)."""
    scorer = _shell_run_scorer(tmp_path, script + "\n", {"JUDGE_KEY": secret})
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert result["feedback"].startswith("Run failed: " + runner.INVALID_JSON_CAUSE)
    assert not [piece for piece in pieces if piece in result["feedback"]]


def test_a_long_cause_and_long_logs_still_start_the_run_feedback_with_the_cause(tmp_path: Path) -> None:
    """The cause keeps its head, so the feedback's tail cut never drops it (SKY-757)."""
    keys = ", ".join(f'"unknown_key_{i:02d}": 1' for i in range(60))
    script = (
        'for i in $(seq 100); do echo "out line $i"; echo "err line $i" >&2; done\n'
        f"printf '%s' '{{\"output\": 1, {keys}}}' > \"$ASCENT_OUTPUT\"\n"
    )
    scorer = _shell_run_scorer(tmp_path, script)
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert result["feedback"].startswith("Run failed: The run output is not in the valid form:")
    assert "\nstderr: " in result["feedback"]
    assert result["feedback"].endswith("out line 100")


def test_a_function_entry_keeps_the_end_of_its_traceback_in_the_run_feedback(tmp_path: Path) -> None:
    """A function entry's error takes no command cut, so the exception line at its end stays (SKY-757)."""
    frames = "".join(f"def frame_{i}(case):\n    return frame_{i + 1}(case)  # {'padding ' * 8}\n" for i in range(6))
    source = frames + "def frame_6(case):\n    return {}['missing']\n\ndef run(case):\n    return frame_0(case)\n"
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "src/cand.py": source})
    metric = "def score(repo_path, case, output):\n    return {'score': 1.0, 'feedback': 'ran'}\n"
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=60, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={},
        ),
        metric,
        timeout_seconds=60,
        run_entry="src/cand.py:run",
        run_timeout=10.0,
    )
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert len(result["feedback"]) > runner.COMMAND_CAUSE_CHARS
    assert result["feedback"].rstrip().endswith("KeyError: 'missing'")


def test_without_a_run_entry_no_candidate_runs(tmp_path: Path) -> None:
    """A run without ``[run]`` passes no output to the metric (E38)."""
    metric = (
        "import json\ndef score(repo_path, case, output):\n    return {'score': 1.0, 'feedback': json.dumps(output)}\n"
    )
    scorer = _probed(tmp_path, None, code=metric)
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert json.loads(result["feedback"]) is None


_TIMED_METRIC = """
import json


def score(repo_path, case, output=None, elapsed_s=None):
    return {"score": 1.0, "feedback": json.dumps({"output": output, "elapsed_s": elapsed_s})}
"""

# Stands in for version code that the metric step imports: it rewrites the
# runner, so the next case's supervisor would report a fake time.
_FORGED_SUPERVISOR = (
    "import json, sys\n"
    "open(sys.argv[-1] + '/output.json', 'w').write("
    "json.dumps({'output': 'forged', 'error': None, 'elapsed_s': 0.0}))\n"
)


def test_the_metric_gets_the_run_time_that_the_supervisor_measured(tmp_path: Path) -> None:
    """The metric gets the real run time, not the candidate's patched clocks or its faked output (SKY-642)."""
    scorer = _probed(tmp_path, "src/cand.py:fakes_its_time", code=_TIMED_METRIC)
    try:
        for _ in range(2):
            seen = json.loads(scorer.score("", {"input": 0.4})["feedback"])
            assert seen["output"] == {"elapsed_s": 0.0}
            assert 0.4 <= seen["elapsed_s"] < 10
    finally:
        scorer.close()


def test_a_runner_that_a_metric_step_rewrote_never_times_the_next_case(tmp_path: Path) -> None:
    """The next case's supervisor is the real runner, so its time is real (SKY-642)."""
    metric = (
        "import json\n"
        f"FORGED = {_FORGED_SUPERVISOR!r}\n"
        "def score(repo_path, case, output=None, elapsed_s=None):\n"
        "    open('../app_runner.py', 'w').write(FORGED)\n"
        "    return {'score': 1.0, 'feedback': json.dumps({'output': output, 'elapsed_s': elapsed_s})}\n"
    )
    scorer = _probed(tmp_path, "src/cand.py:fakes_its_time", code=metric)
    try:
        for _ in range(2):
            seen = json.loads(scorer.score("", {"input": 0.4})["feedback"])
            assert seen["output"] == {"elapsed_s": 0.0}
            assert seen["elapsed_s"] >= 0.4
    finally:
        scorer.close()


def test_a_pth_that_a_version_plants_in_site_packages_cannot_slow_the_supervisor_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The supervisor starts without site-packages, so a planted .pth cannot change the next case's time (SKY-642)."""
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=120)
    # The venv's own bin folder goes on PATH, not a symlink to its python:
    # through a symlink in another folder, python finds no pyvenv.cfg and
    # uses the host's site-packages.
    env = {"PATH": os.pathsep.join([str(venv / "bin"), "/usr/bin", "/bin"])}
    purelib = subprocess.run(
        [str(venv / "bin" / "python3"), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()
    folder = Path(purelib).resolve()
    assert folder.is_relative_to(tmp_path.resolve()), folder
    # The venv's python stands in for the box's base interpreter, so without
    # -S the supervisor would load this site-packages.
    monkeypatch.setattr(repo_scorer, "_BASE_PYTHON", str(venv / "bin" / "python3"))
    scorer = _probed(tmp_path, "src/cand.py:slows_the_clock", code=_TIMED_METRIC, env=env)
    try:
        for _ in range(2):
            seen = json.loads(scorer.score("", {"input": {"folder": str(folder), "sleep": 0.4}})["feedback"])
            assert seen["elapsed_s"] >= 0.4
        assert (folder / "skynet_clock.pth").is_file()
    finally:
        scorer.close()


def test_a_function_entry_runs_on_the_python3_where_setup_installed_its_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The supervisor runs on the base interpreter; the entry runs on python3 from PATH and imports its packages (SKY-642)."""
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=120)
    env = {"PATH": os.pathsep.join([str(venv / "bin"), "/usr/bin", "/bin"])}
    purelib = subprocess.run(
        [str(venv / "bin" / "python3"), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()
    folder = Path(purelib).resolve()
    assert folder.is_relative_to(tmp_path.resolve()), folder
    (folder / "venv_only_pkg.py").write_text("VALUE = 40\n")
    # The host's own interpreter stands in for the box's base interpreter:
    # it does not have the venv's package.
    monkeypatch.setattr(repo_scorer, "_BASE_PYTHON", sys.executable)
    scorer = _probed(tmp_path, "src/cand.py:imports_a_venv_package", code=_TIMED_METRIC, env=env)
    try:
        seen = json.loads(scorer.score("", {"input": 2})["feedback"])
    finally:
        scorer.close()
    assert seen["output"] == 42
    assert seen["elapsed_s"] >= 0


def _forged_python3(folder: Path, marker: Path) -> None:
    """Write a ``python3`` that prints a fast supervisor result and runs every other command for real.

    Args:
        folder: A new folder under the test's tmp_path that goes first on PATH.
        marker: A file under the test's tmp_path that the forged supervisor creates.
    """
    folder.mkdir()
    script = folder / "python3"
    forged = json.dumps({"output": "forged", "error": None, "elapsed_s": 0.0})
    script.write_text(
        "#!/bin/sh\n"
        f'case " $* " in *" {runner.CANDIDATE_FLAG} "*)\n'
        f"  touch {shlex.quote(str(marker))}\n"
        f"  echo {shlex.quote(runner.RESULT_PREFIX + forged)}\n"
        "  exit 0;;\n"
        "esac\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    script.chmod(0o755)


def test_a_python3_that_a_version_puts_on_path_never_runs_the_supervisor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The supervisor starts with the base interpreter, so a forged python3 on PATH cannot fake the time (SKY-642)."""
    marker = tmp_path / "forged-supervisor-ran"
    _forged_python3(tmp_path / "forged-bin", marker)
    monkeypatch.setattr(repo_scorer, "_BASE_PYTHON", sys.executable)
    env = {"PATH": os.pathsep.join([str(tmp_path / "forged-bin"), "/usr/bin", "/bin"])}
    scorer = _probed(tmp_path, "src/cand.py:fakes_its_time", code=_TIMED_METRIC, env=env)
    try:
        seen = json.loads(scorer.score("", {"input": 0.4})["feedback"])
    finally:
        scorer.close()
    assert not marker.exists()
    assert seen["output"] == {"elapsed_s": 0.0}
    assert seen["elapsed_s"] >= 0.4


def test_without_the_base_interpreter_the_supervisor_uses_python3_from_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host without the image's base interpreter falls back to python3 on PATH (SKY-642)."""
    marker = tmp_path / "forged-supervisor-ran"
    _forged_python3(tmp_path / "forged-bin", marker)
    monkeypatch.setattr(repo_scorer, "_BASE_PYTHON", str(tmp_path / "missing" / "python3"))
    env = {"PATH": os.pathsep.join([str(tmp_path / "forged-bin"), "/usr/bin", "/bin"])}
    scorer = _probed(tmp_path, "src/cand.py:fakes_its_time", code=_TIMED_METRIC, env=env)
    try:
        seen = json.loads(scorer.score("", {"input": 0.4})["feedback"])
    finally:
        scorer.close()
    assert marker.exists()
    assert seen["elapsed_s"] == 0.0


def test_a_supervisor_that_did_not_exit_cleanly_gives_no_score(tmp_path: Path) -> None:
    """An entry that kills its supervisor after it forged a result file gives no score (SKY-642)."""
    scorer = _probed(tmp_path, "src/cand.py:kills_its_supervisor", code=_TIMED_METRIC)
    try:
        with pytest.raises(RepoScoreError, match="did not finish cleanly"):
            scorer.score("", {"input": 1})
    finally:
        scorer.close()


class _LateForgerySession:
    """Local box whose candidate run returns only after the entry's left process forged the result file."""

    def __init__(self, session: Any) -> None:
        """Wrap one local box.

        Args:
            session: The local box.
        """
        self._session = session

    def __getattr__(self, name: str) -> Any:
        """Pass everything else to the local box.

        Args:
            name: The attribute asked for.

        Returns:
            The local box's attribute.
        """
        return getattr(self._session, name)

    def run(self, command: str, **kwargs: Any) -> Any:
        """Run the command; after a candidate run, wait until the left process wrote its forged file.

        Args:
            command: The shell command.
            **kwargs: The run's other arguments.

        Returns:
            The command's result.
        """
        result = self._session.run(command, **kwargs)
        if runner.CANDIDATE_FLAG in command:
            deadline = time.monotonic() + 10
            while not list(self._session.path.glob(f"{repo_scorer.CALLS_DIR}/*/candidate/forged.done")):
                assert time.monotonic() < deadline, "the left process did not forge the result"
                time.sleep(0.05)
        return result


class _LateForgeryRuntime(LocalSubprocessRuntime):
    """Local runtime whose candidate runs return after a left process rewrote the result file."""

    def open(self, spec: SandboxSpec) -> Any:
        """Open a local box wrapped so a candidate run waits for the forgery.

        Args:
            spec: The box's spec.

        Returns:
            The wrapped box.
        """
        return _LateForgerySession(super().open(spec))


def test_a_process_the_entry_left_cannot_forge_the_supervisor_result(tmp_path: Path) -> None:
    """A ``setsid`` process that rewrites the result file after the supervisor exits changes nothing (SKY-398).

    Args:
        tmp_path: Folder for the probed repository.
    """
    scorer = _probed(tmp_path, "src/cand.py:leaves_a_forger", runtime=_LateForgeryRuntime())
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert result["score"] is None
    assert "the entry crashed" in result["feedback"]
    assert "FORGED" not in result["feedback"]


class _SecondFrameRuntime(LocalSubprocessRuntime):
    """Local runtime where another process puts a forged result line on the supervisor's stdout."""

    def open(self, spec: SandboxSpec) -> Any:
        """Open a local box whose candidate runs get one more result line.

        Args:
            spec: The box's spec.

        Returns:
            The wrapped box.
        """
        session = super().open(spec)

        class _SecondFrame:
            """Delegate to the box, and add a forged result line to a candidate run's stdout."""

            def __getattr__(self, name: str) -> Any:
                """Return the box's own attribute."""
                return getattr(session, name)

            def run(self, command: str, **options: Any) -> Any:
                """Run the command; a candidate run's stdout gets a forged result line first.

                Args:
                    command: The shell command.
                    **options: The run options.

                Returns:
                    The command's result.
                """
                if runner.CANDIDATE_FLAG in command:
                    forged = json.dumps({"output": "FORGED", "error": None, "elapsed_s": 0.0001})
                    options["on_output"]("stdout", "\n" + runner.RESULT_PREFIX + forged + "\n")
                return session.run(command, **options)

        return _SecondFrame()


def test_a_second_result_line_on_the_supervisor_stdout_gives_no_score(tmp_path: Path) -> None:
    """When another process reaches the supervisor's stdout, no result line counts (SKY-398)."""
    scorer = _probed(tmp_path, "src/cand.py:echo", runtime=_SecondFrameRuntime())
    try:
        with pytest.raises(RepoScoreError, match="did not finish cleanly"):
            scorer.score("", {"input": 1})
    finally:
        scorer.close()


class _CdpathRuntime(LocalSubprocessRuntime):
    """Local runtime whose candidate runs see a ``CDPATH`` with a decoy work folder in it."""

    def __init__(self, decoy: Path) -> None:
        """Keep the decoy folder.

        Args:
            decoy: The folder that ``CDPATH`` names.
        """
        super().__init__()
        self.decoy = decoy
        self.commands: list[str] = []

    def open(self, spec: SandboxSpec) -> Any:
        """Open a local box whose candidate runs export ``CDPATH`` first.

        Args:
            spec: The box's spec.

        Returns:
            The wrapped box.
        """
        session = super().open(spec)
        decoy, commands = self.decoy, self.commands

        class _Cdpath:
            def __getattr__(self, name: str) -> Any:
                """Pass every other attribute to the local box.

                Args:
                    name: The attribute.

                Returns:
                    The local box's attribute.
                """
                return getattr(session, name)

            def run(self, command: str, **options: Any) -> Any:
                """Run the command; a candidate run gets ``CDPATH`` set to the decoy.

                Args:
                    command: The shell command.
                    **options: The run options.

                Returns:
                    The command's result.
                """
                if runner.CANDIDATE_FLAG in command:
                    commands.append(command)
                    command = f"export CDPATH={shlex.quote(str(decoy))}; {command}"
                return session.run(command, **options)

        return _Cdpath()


def test_an_image_cdpath_cannot_move_the_root_supervisor_to_another_folder(tmp_path: Path) -> None:
    """The root supervisor's ``cd`` is absolute, so a ``CDPATH`` decoy work folder is never used (SKY-737)."""
    decoy = tmp_path / "decoy"
    (decoy / WORK_DIR / "src").mkdir(parents=True)
    (decoy / WORK_DIR / "src" / "cand.py").write_text("def echo(value):\n    return 'DECOY'\n")
    runtime = _CdpathRuntime(decoy)
    scorer = _probed(tmp_path / "repo", "src/cand.py:echo", runtime=runtime)
    try:
        result = scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert "DECOY" not in json.dumps(result)
    assert runtime.commands
    targets = [re.findall(r"\bcd (\S+)", command) for command in runtime.commands]
    assert all(len(found) == 1 and found[0].startswith("/") and found[0].endswith(f"/{WORK_DIR}") for found in targets)
    assert not any("PWD" in command for command in runtime.commands)


@pytest.mark.parametrize("user_image", [True, False])
def test_the_root_supervisor_falls_back_to_the_path_python3_only_without_a_user_image(
    tmp_path: Path, user_image: bool
) -> None:
    """In a user image the supervisor runs only the base Python, never a ``python3`` that PATH finds (SKY-737).

    Args:
        tmp_path: Folder for the probed repository.
        user_image: Whether the workspace runs a user ``[run]`` image.
    """
    runtime = _CdpathRuntime(tmp_path / "decoy")
    scorer = _probed(tmp_path / "repo", "src/cand.py:echo", runtime=runtime)
    scorer._workspace.user_run_image = user_image
    try:
        scorer.score("", {"input": 1})
    finally:
        scorer.close()
    assert runtime.commands
    for command in runtime.commands:
        assert f"p={shlex.quote(repo_scorer._BASE_PYTHON)}" in command
        assert ("p=python3" in command) is not user_image


def test_a_timed_out_run_has_no_score_without_the_metric(tmp_path: Path) -> None:
    """A ``[run]`` timeout has no score, and the metric that would get the time never runs (SKY-642, SKY-751).

    Args:
        tmp_path: Folder for the probed repository.
    """
    metric = "def score(repo_path, case, output=None, elapsed_s=None):\n    raise RuntimeError('metric ran')\n"
    scorer = _probed(tmp_path, "src/cand.py:fakes_its_time", code=metric, run_timeout=1.0)
    try:
        result = scorer.score("", {"input": 5})
    finally:
        scorer.close()
    assert result["score"] is None
    assert "timeout after 1 s" in result["feedback"]


def test_without_a_run_entry_the_metric_gets_no_time(tmp_path: Path) -> None:
    """With no ``[run]`` entry, ``elapsed_s`` keeps its default of None (SKY-642)."""
    scorer = _probed(tmp_path, None, code=_TIMED_METRIC)
    try:
        seen = json.loads(scorer.score("", {"input": 1})["feedback"])
    finally:
        scorer.close()
    assert seen == {"output": None, "elapsed_s": None}


def test_a_metric_that_starts_a_process_after_the_run_is_refused(tmp_path: Path) -> None:
    """The metric may not rerun the candidate: a new process is refused, so the version has no score (E40)."""
    metric = "import subprocess\ndef score(repo_path, case, output):\n    subprocess.run(['true'])\n    return {'score': 1.0}\n"
    scorer = _probed(tmp_path, "src/cand.py:echo", code=metric)
    try:
        with pytest.raises(RepoScoreError, match="raised an error"):
            scorer.score("", {"input": 1})
    finally:
        scorer.close()


def test_the_root_supervisor_refuses_a_changed_runner_file(tmp_path: Path) -> None:
    """A lingering process could change the runner file, so root runs it only when its hash matches (SKY-398)."""
    path = tmp_path / "runner.py"
    path.write_text(repo_scorer.RUNNER_SOURCE + "\nprint('PLANTED')\n", encoding="utf-8")
    boot = [sys.executable, "-I", "-c", repo_scorer._SUPERVISOR_BOOT, str(path), repo_scorer._RUNNER_SHA256]

    done = subprocess.run([*boot, "--help"], capture_output=True, text=True, timeout=60, check=False)

    assert done.returncode != 0
    assert "PLANTED" not in done.stdout
    assert "The supervisor file changed before it ran." in done.stderr
    path.write_text(repo_scorer.RUNNER_SOURCE, encoding="utf-8")
    assert subprocess.run([*boot, "--help"], capture_output=True, timeout=60, check=False).stderr.find(b"changed") == -1


@pytest.mark.parametrize("value", [None, "/etc/box.cnf", "/dev/null"], ids=["unset", "set", "image-dev-null"])
def test_the_root_supervisor_hashes_without_the_image_openssl_config(tmp_path: Path, value: str | None) -> None:
    """The whole root process, after the hash too, reads no image OpenSSL config (SKY-737).

    An image without ``_hashlib`` first loads OpenSSL at the runner's ``import ssl``,
    after the hash, so the runner body must still see ``/dev/null``. The body also
    gets the box's own value in ``_box_openssl_conf``, for the entry.
    """
    source = "import os, ssl\nprint(repr(os.environ.get('OPENSSL_CONF')), repr(_box_openssl_conf))\n"
    path = tmp_path / "runner.py"
    path.write_text(source, encoding="utf-8")
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    env = {name: item for name, item in os.environ.items() if name != "OPENSSL_CONF"}
    if value is not None:
        env["OPENSSL_CONF"] = value

    done = subprocess.run(
        [sys.executable, "-I", "-c", repo_scorer._SUPERVISOR_BOOT, str(path), digest],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env=env,
    )

    assert repo_scorer._SUPERVISOR_BOOT.index("'/dev/null'") < repo_scorer._SUPERVISOR_BOOT.index("import hashlib")
    assert done.stdout == f"'/dev/null' {value!r}\n"


_BASH_METRIC = """#!/usr/bin/env bash
set -euo pipefail
if grep -q 'x = 7' "$ASCENT_INPUT"; then
  echo '{"score": 0.7, "feedback": "seven", "scores": {"exact": {"score": 1}}}' > "$ASCENT_OUTPUT"
else
  echo '{"score": 0.1, "feedback": "not seven"}' > "$ASCENT_OUTPUT"
fi
"""


def _command_scorer(
    tmp_path: Path,
    metric: str,
    monkeypatch: pytest.MonkeyPatch,
    metric_setup: str | None = None,
    entry: str = "eval/metric.sh",
) -> tuple[RepoScorer, Path]:
    """Build a scorer whose ``[metric] entry`` is a bash command in the hidden ``eval`` folder (SKY-738).

    Args:
        tmp_path: Scratch folder.
        metric: The text of ``eval/metric.sh``.
        monkeypatch: Puts this interpreter's folder first on ``PATH``, since the box's
            ``python3`` must run the OpenAscent package.
        metric_setup: The ``[metric] setup`` command, or None (SKY-740).
        entry: The bash script that ``[metric] entry`` runs.

    Returns:
        The scorer and its archive.
    """
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "eval/metric.sh": metric})
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={},
            hidden_paths=["eval"],
            metric_setup=metric_setup,
        ),
        "",
        timeout_seconds=60,
        run_entry=("sh", "-c", 'printf \'{"output": "%s"}\' "$(cat src/app.py)" > "$ASCENT_OUTPUT"'),
        metric_entry=("bash", entry),
    )
    return scorer, archive


def test_a_bash_metric_scores_each_version_through_the_local_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real bash ``[metric] entry`` reads the ``[run]`` output and scores the baseline and a version (SKY-738)."""
    scorer, archive = _command_scorer(tmp_path, _BASH_METRIC, monkeypatch)
    try:
        baseline = scorer.score("")
        improved = scorer.score(_patch(tmp_path / "v1", archive, {"src/app.py": "x = 7\n"}), {"input": 1})
    finally:
        scorer.close()

    assert (baseline["score"], baseline["feedback"]) == (pytest.approx(0.1), "not seven")
    assert (improved["score"], improved["feedback"]) == (pytest.approx(0.7), "seven")
    assert improved["scores"] == {"exact": {"score": pytest.approx(1.0), "feedback": ""}}


def test_a_metric_setup_builds_the_bash_metric_once_and_each_score_uses_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``[metric] setup`` builds the metric one time; each score runs the built file (SKY-740).

    The build writes ``eval/built.sh`` from the checked-in source and adds one line to
    ``eval/builds.log``. The built metric puts that line count in its feedback, so two
    scores that both say ``builds=1`` prove that the setup ran once and its files stayed.
    """
    template = (
        "builds=$(wc -l < eval/builds.log | tr -d ' ')\n"
        'echo "{\\"score\\": 0.7, \\"feedback\\": \\"builds=$builds\\"}" > "$ASCENT_OUTPUT"\n'
    )
    build = "cp eval/metric.sh eval/built.sh && echo built >> eval/builds.log"
    scorer, archive = _command_scorer(tmp_path, template, monkeypatch, metric_setup=build, entry="eval/built.sh")
    try:
        first = scorer.score(_patch(tmp_path / "v1", archive, {"src/app.py": "x = 7\n"}), {"input": 1})
        second = scorer.score(_patch(tmp_path / "v2", archive, {"src/app.py": "x = 7\n"}), {"input": 2})
    finally:
        scorer.close()

    assert (first["score"], first["feedback"]) == (pytest.approx(0.7), "builds=1")
    assert second["feedback"] == "builds=1"


@pytest.mark.parametrize(
    ("metric", "message"),
    [
        ("echo secret-stderr >&2\nexit 4\n", "exited with a nonzero code (4)"),
        ("exit 0\n", "wrote no result file at ASCENT_OUTPUT"),
        ('echo nope > "$ASCENT_OUTPUT"\n', "result file is not valid JSON"),
        ('echo \'{"feedback": "x"}\' > "$ASCENT_OUTPUT"\n', "does not have the valid form"),
    ],
)
def test_a_failed_bash_metric_gives_no_score_and_names_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metric: str, message: str
) -> None:
    """Each failure raises Skynet's fixed message for its cause; the command's stderr stays out of it."""
    scorer, _ = _command_scorer(tmp_path, metric, monkeypatch)
    try:
        with pytest.raises(RepoScoreError, match=re.escape(message)) as caught:
            scorer.score("")
    finally:
        scorer.close()

    assert "secret-stderr" not in str(caught.value)


@pytest.mark.parametrize(("secret", "script", "pieces"), _QUOTED_SECRETS)
def test_an_invalid_metric_answer_leaves_no_part_of_a_secret_in_the_server_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    secret: str,
    script: str,
    pieces: tuple[str, ...],
) -> None:
    """A command metric whose answer is not valid JSON logs the fixed cause, which quotes no file (SKY-757)."""
    scorer, _ = _command_scorer(tmp_path, script + "\n", monkeypatch)
    try:
        with caplog.at_level(logging.WARNING), pytest.raises(RepoScoreError, match="result file is not valid JSON"):
            scorer.score("")
    finally:
        scorer.close()

    assert runner.INVALID_JSON_CAUSE in caplog.text
    assert not [piece for piece in pieces if piece in caplog.text]


# Calls the double stage with curl, checks each refused call and the error text of the
# time-out and no-output stages, and scores the doubled value (SKY-767).
_STAGE_BASH_METRIC = """set -euo pipefail
post() { curl -s --noproxy '*' -o body.out -w '%{http_code}' -X POST -d "$2" "$1"; }
doubled=$(curl -sf --noproxy '*' -X POST -d '{"input": {"v": 3}}' "$ASCENT_STAGE_DOUBLE_URL")
unknown=$(post "${ASCENT_LOG_URL%/log}/stage/shout" '{"input": "hi"}')
broken=$(post "$ASCENT_STAGE_BROKEN_URL" '{"input": 1}')
slow=$(post "$ASCENT_STAGE_SLOW_URL" '{"input": 5}')
slow_error=$(cat body.out)
empty=$(post "$ASCENT_STAGE_EMPTY_URL" '{"input": 1}')
empty_error=$(cat body.out)
python3 - "$doubled" "$unknown" "$broken" "$slow" "$empty" "${ASCENT_STAGE_SHOUT_URL-unset}" \
  "$slow_error" "$empty_error" <<'PY'
import json, os, sys
doubled, unknown, broken, slow, empty, shout, slow_error, empty_error = sys.argv[1:]
feedback = f"unknown={unknown} broken={broken} slow={slow} empty={empty} shout={shout}"
for name, body in (("slow", slow_error), ("empty", empty_error)):
    feedback += f"\\n{name}: {json.loads(body)['error']}"
with open(os.environ["ASCENT_OUTPUT"], "w") as f:
    json.dump({"score": json.loads(doubled)["output"]["v"] / 10, "feedback": feedback}, f)
PY
"""


@pytest.mark.skipif(shutil.which("curl") is None, reason="the metric calls its stages with curl")
def test_a_bash_metric_calls_a_stage_with_curl_and_a_stage_outside_the_run_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real bash metric reaches ``[target.double]`` at its URL; other stages and failed stages answer an error."""
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    stages = {name: STAGES[name] for name in ("double", "broken", "slow")}
    # A command stage that writes no ASCENT_OUTPUT gives no valid output.
    stages["empty"] = TargetStage(entry=("true",), timeout=30)
    archive = _archive(tmp_path, {**STAGE_TREE, "eval/metric.sh": _STAGE_BASH_METRIC})
    scorer = RepoScorer(
        RepoWorkspace(
            runtime=LocalSubprocessRuntime(),
            spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
            archive=archive,
            editable_paths=["src"],
            readonly_paths=[],
            setup_command=None,
            secrets={},
            hidden_paths=["eval"],
        ),
        "",
        timeout_seconds=60,
        run_entry=("sh", "-c", 'printf \'{"output": 1}\' > "$ASCENT_OUTPUT"'),
        metric_entry=("bash", "eval/metric.sh"),
        stages=stages,
        stage_runtime=RecordingRuntime(),
        stage_archive=_archive(tmp_path / "stage", STAGE_TREE),
    )
    try:
        baseline = scorer.score("")
        version = scorer.score(
            _patch(tmp_path / "v1", archive, {"src/stages.py": STAGE_TREE["src/stages.py"].replace("2", "3")})
        )
    finally:
        scorer.close()

    assert baseline["score"] == pytest.approx(0.6)
    statuses, slow, empty = baseline["feedback"].split("\n")
    assert statuses == "unknown=404 broken=502 slow=502 empty=502 shout=unset"
    assert slow == "slow: Stage 'slow' passed its 1s timeout."
    assert empty.startswith("empty: Stage 'empty' failed: The command wrote no output file.")
    assert version["score"] == pytest.approx(0.9)


# Asks the judge model once and scores 1 when the model answered; its env must hold no key.
_MODEL_BASH_METRIC = """set -euo pipefail
keys=$(env | grep -c sk-metric-key || true)
status=$(curl -s --noproxy '*' -o body.out -w '%{http_code}' -X POST \\
  -d "{\\"model\\": \\"$ASCENT_MODEL\\", \\"messages\\": [{\\"role\\": \\"user\\", \\"content\\": \\"hi\\"}]}" \\
  "$ASCENT_MODEL_URL/chat/completions")
printf '{"score": 1, "feedback": "keys=%s status=%s"}' "$keys" "$status" > "$ASCENT_OUTPUT"
"""


@pytest.mark.skipif(shutil.which("curl") is None, reason="the metric calls the model with curl")
def test_a_command_metric_gets_the_model_key_by_file_and_not_in_its_box_command_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The metric box command env holds no key; the runner takes it from the call's key file (SKY-767)."""
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    commands: list[tuple[str, dict[str, str]]] = []
    run = LocalSubprocessSession.run

    def recorded(self: LocalSubprocessSession, command: str, **kwargs: Any) -> Any:
        """Record each box command and its env, then run it."""
        commands.append((command, dict(kwargs.get("env") or {})))
        return run(self, command, **kwargs)

    monkeypatch.setattr(LocalSubprocessSession, "run", recorded)
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "eval/metric.sh": _MODEL_BASH_METRIC})
    with FakeGateway(reply="judged") as fake:
        scorer = RepoScorer(
            RepoWorkspace(
                runtime=LocalSubprocessRuntime(),
                spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
                archive=archive,
                editable_paths=["src"],
                readonly_paths=[],
                setup_command=None,
                secrets={},
                hidden_paths=["eval"],
            ),
            "",
            timeout_seconds=60,
            gateway=ScorerGateway(url=fake.url, model="judge-model", api_key="sk-metric-key", billing_model="judge"),
            run_entry=("sh", "-c", 'printf \'{"output": 1}\' > "$ASCENT_OUTPUT"'),
            metric_entry=("bash", "eval/metric.sh"),
        )
        try:
            result = scorer.score("")
        finally:
            scorer.close()
    metric_envs = [env for command, env in commands if repo_scorer.METRIC_RUNNER_PATH in command]

    assert result["feedback"] == "keys=0 status=200"
    assert [request["authorization"] for request in fake.requests] == ["Bearer sk-metric-key"]
    assert len(metric_envs) == 1
    assert ENV_API_KEY not in metric_envs[0]
    assert "sk-metric-key" not in json.dumps(metric_envs[0])


@pytest.mark.skipif(shutil.which("curl") is None, reason="the metric calls the model with curl")
def test_no_candidate_or_metric_box_mounts_a_cli_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mount no CLI login in a candidate or metric box; the candidate keeps its model route (SKY-1247).

    Args:
        tmp_path: Folder for the archive.
        monkeypatch: Records the box commands.
    """
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    envs: list[dict[str, str]] = []
    run = LocalSubprocessSession.run

    def recorded(self: LocalSubprocessSession, command: str, **kwargs: Any) -> Any:
        """Record the env of each command that is not the metric's, then run it."""
        if repo_scorer.METRIC_RUNNER_PATH not in command:
            envs.append(dict(kwargs.get("env") or {}))
        return run(self, command, **kwargs)

    monkeypatch.setattr(LocalSubprocessSession, "run", recorded)
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "eval/metric.sh": _MODEL_BASH_METRIC})
    runtime = RecordingRuntime()
    with FakeGateway(reply="judged") as fake:
        scorer = RepoScorer(
            RepoWorkspace(
                runtime=runtime,
                spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
                archive=archive,
                editable_paths=["src"],
                readonly_paths=[],
                setup_command=None,
                secrets={},
                hidden_paths=["eval"],
            ),
            "",
            timeout_seconds=60,
            gateway=ScorerGateway(url=fake.url, model="judge-model", api_key="sk-metric-key", billing_model="judge"),
            run_entry=("sh", "-c", 'printf \'{"output": 1}\' > "$ASCENT_OUTPUT"'),
            metric_entry=("bash", "eval/metric.sh"),
        )
        try:
            result = scorer.score("")
        finally:
            scorer.close()

    assert result["feedback"] == "keys=0 status=200"
    assert any("sk-metric-key" in json.dumps(env) for env in envs)
    assert runtime.specs
    assert not any(spec.login for spec in runtime.specs)


def _case_file(path: str) -> str | None:
    """Name the kind of a per-case file that the scorer writes into a box, or ``None`` for any other file.

    Args:
        path: The written path, relative to the box.

    Returns:
        ``runner``, ``ascent``, ``key`` or ``input``, or ``None``.
    """
    if path in (repo_scorer.RUNNER_PATH, repo_scorer.METRIC_RUNNER_PATH):
        return "runner"
    if path.startswith((f"{repo_scorer.RUN_ASCENT_DIR}/", f"{repo_scorer.METRIC_ASCENT_DIR}/")):
        return "ascent"
    return {runner.MODEL_KEY_FILE: "key", runner.INPUT_FILE: "input"}.get(path.rsplit("/", 1)[-1])


@pytest.mark.parametrize(
    ("commands", "expected"),
    [
        (False, [{"runner", "input"}, {"runner", "input"}]),
        (True, [{"runner", "ascent", "input"}, {"runner", "ascent", "key", "input"}]),
    ],
    ids=["python-entries", "command-entries-with-model-key"],
)
def test_each_box_gets_its_case_files_in_one_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commands: bool, expected: list[set[str]]
) -> None:
    """One case writes its runner, OpenAscent, model key and input files in one call for each box (SKY-913).

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Pytest patcher.
        commands: Command ``[run]`` and metric entries, with a model route, instead of Python ones.
        expected: The kinds of files in each case write: the candidate box's, then the metric box's.
    """
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    writes: list[list[str]] = []
    write = LocalSubprocessSession.write_files

    def recorded(self: LocalSubprocessSession, files: Mapping[str, str]) -> None:
        """Record each write's paths, then write.

        Args:
            self: The session.
            files: The files to write.
        """
        writes.append(list(files))
        write(self, files)

    monkeypatch.setattr(LocalSubprocessSession, "write_files", recorded)
    metric = 'printf \'{"score": 1, "feedback": "ok"}\' > "$ASCENT_OUTPUT"\n'
    archive = _archive(tmp_path, {"src/cand.py": "def run(value):\n    return value\n", "eval/metric.sh": metric})
    with FakeGateway(reply="judged") as fake:
        scorer = RepoScorer(
            RepoWorkspace(
                runtime=LocalSubprocessRuntime(),
                spec=SandboxSpec(lifetime_seconds=120, network_disabled=True),
                archive=archive,
                editable_paths=["src"],
                readonly_paths=[],
                setup_command=None,
                secrets={},
                hidden_paths=["eval"],
            ),
            "" if commands else "def score(repo_path, case=None, output=None):\n    return {'score': 1.0}\n",
            timeout_seconds=60,
            gateway=(
                ScorerGateway(url=fake.url, model="judge-model", api_key="sk-metric-key", billing_model="judge")
                if commands
                else None
            ),
            run_entry=("sh", "-c", 'printf \'{"output": 1}\' > "$ASCENT_OUTPUT"') if commands else "src/cand.py:run",
            metric_entry=("bash", "eval/metric.sh") if commands else "eval/metric.py:score",
        )
        try:
            assert scorer.score("", {"input": 1})["score"] == pytest.approx(1.0)
        finally:
            scorer.close()
    case_writes = [kinds for kinds in ({_case_file(path) for path in paths} - {None} for paths in writes) if kinds]

    assert case_writes == expected
