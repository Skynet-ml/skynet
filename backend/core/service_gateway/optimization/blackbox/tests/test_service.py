"""End-to-end tests for the job entry points with a fake reflection LM."""

from __future__ import annotations

import json
import logging
import re
import shlex
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from gepa.image import Image

from core.api.errors import DomainError
from core.billing.signals import BudgetReached
from core.config import settings
from core.constants import (
    DETAIL_BASELINE,
    DETAIL_OPTIMIZED,
    PROGRESS_BASELINE,
    PROGRESS_CANDIDATE,
    PROGRESS_EVALUATION_STARTED,
    PROGRESS_LANE_COMPLETED,
    PROGRESS_LANE_HANDOFF,
    PROGRESS_LANE_STARTED,
    PROGRESS_OPTIMIZED,
    PROGRESS_OPTIMIZER,
    TQDM_N_KEY,
    TQDM_PERCENT_KEY,
    TQDM_TOTAL_KEY,
)
from core.exceptions import ServiceError
from core.models import blackbox as blackbox_models
from core.models.blackbox import (
    BLACKBOX_ENGINE_BEST_OF_N,
    BLACKBOX_ENGINE_GEPA,
    BLACKBOX_HARNESSES,
    BLACKBOX_REPO_ENGINES,
    MAX_SCORER_RUNS,
    BlackboxProposer,
    BlackboxRepoSource,
    BlackboxRunRequest,
    BlackboxRunResponse,
    BlackboxScorer,
    BlackboxShinkaSettings,
    BlackboxTarget,
)
from core.models.common import SplitFractions
from core.models.results import ModelTokenUsage
from core.models.tests.test_blackbox import _repo_request

from .. import autoresearch as autoresearch_mod
from .. import runner, sandbox_log
from .. import scorer as scorer_mod
from .. import service as service_mod
from .. import shinka_evolve as shinka_evolve_mod
from ..agent_runs import PHASE_BASELINE, PHASE_FINAL
from ..auto import LaneOutcome
from ..harness import ENV_API_KEY, GatewayConfig
from ..harnesses import REGISTRY
from ..native_runtime import NativeOptions
from ..protocol import (
    METRIC_ERROR,
    NO_FEEDBACK_WARNING,
    RUN_FAILED_STATUS,
    UNSCORED,
    BudgetExhaustedError,
    Candidate,
    EngineContext,
    EvalServer,
    RepoSeed,
    Result,
    Task,
    candidate_key,
)
from ..sandbox import (
    JOB_TAG,
    LocalSubprocessSession,
    SandboxRuntime,
    SandboxSession,
    SandboxSpec,
    current_sandbox_runtime,
)
from ..sandbox_scorer import RUNNER_SOURCE, ScorerGateway, ScorerUsage, scorer_gateway
from ..scorer import JobScorer, RemoteScorer
from ..service import run_blackbox_optimization, validate_blackbox_payload
from ..upstream import AUTO_ENGINES
from .mocks import (
    VOWEL_SCORER_CODE,
    FakeGateway,
    FakeReflectionLM,
    vowel_scorer,
)
from .test_repo_scorer import _probed

_CASES = [{"target": "aeiou", "i": i} for i in range(10)]


def test_byok_novelty_requires_embedding_provider() -> None:
    """Reject a BYOK novelty route whose provider cannot serve embeddings."""
    payload = _payload(
        strategy={"mode": "single", "engine": "shinka_evolve"},
        shinka={"novelty": True},
        max_cost_cents=100,
        reflection_model_config={"name": "anthropic/claude-sonnet-4", "token_source": "byok"},
    )
    with pytest.raises(DomainError) as error:
        validate_blackbox_payload(payload, verify_scorer=False)
    assert error.value.code == "submission.byok_novelty_unsupported"


def test_job_validation_rejects_saved_custom_base_as_service_error() -> None:
    """Report unsupported novelty through the service error contract."""
    payload = _payload(
        shinka={"novelty": True}, reflection_model_config={"name": "openai/model", "token_source": "byok"}
    )
    with pytest.raises(DomainError):
        service_mod.validate_job(payload, api_bases={"openai": "https://public.example/v1"})


class _SandboxScorer:
    """Score python scorer code through the runner's file contract, in one box per job.

    Production repository runs score in the trusted parent's boxes, so only
    these engine tests score python code directly (SKY-834).
    """

    def __init__(
        self,
        code: str,
        *,
        runtime: SandboxRuntime,
        gateway: ScorerGateway | None,
        timeout_seconds: float,
        job_id: str | None = None,
    ) -> None:
        """Bind scorer code to a runtime without opening a box yet.

        Args:
            code: The scorer source.
            runtime: Where the box opens.
            gateway: Where the scorer's ``llm()`` calls go, or ``None``.
            timeout_seconds: Longest one call may run.
            job_id: Tags the box with the job, when known.
        """
        self._code = code
        self._runtime = runtime
        self._gateway = gateway
        self._timeout_seconds = timeout_seconds
        injected = gateway.injected_headers() if gateway is not None and runtime.injects_headers else {}
        self._env_key = gateway.api_key if gateway is not None and not injected else None
        self._spec = SandboxSpec(
            lifetime_seconds=settings.vercel_sandbox_max_lifetime_seconds,
            tags={JOB_TAG: job_id} if job_id else {},
            inject_headers=injected,
            private=True,
        )
        self._session: SandboxSession | None = None
        self._calls = 0
        self._lock = threading.Lock()
        self.usage: ScorerUsage | None = ScorerUsage(gateway.billing_model) if gateway is not None else None

    def __call__(self, candidate: Candidate, case: Any = None) -> tuple[float, dict[str, Any]]:
        """Score ``candidate`` on ``case`` in the job's box.

        Args:
            candidate: The version to score.
            case: The case, if any.

        Returns:
            The score and side information, with image data URLs as ``Image`` values.

        Raises:
            ServiceError: When the scorer failed, timed out or wrote no output.
        """
        with self._lock:
            if self._session is None:
                session = self._runtime.open(self._spec)
                session.write_files({"app_runner.py": RUNNER_SOURCE, runner.CODE_FILE: self._code})
                self._session = session
            self._calls += 1
            session, call_dir = self._session, f"calls/{self._calls:06d}"
        payload = {
            "candidate": candidate,
            "case": case,
            "gateway": self._gateway.runner_payload() if self._gateway is not None else None,
        }
        session.write_files(
            {f"{call_dir}/{runner.INPUT_FILE}": json.dumps(payload, default=runner.side_info_json_default)}
        )
        with sandbox_log.event_scope(source="scorer"):
            result = session.run(
                f"python3 app_runner.py {shlex.quote(call_dir)}",
                env={ENV_API_KEY: self._env_key} if self._env_key else None,
                timeout_seconds=self._timeout_seconds,
                on_output=sandbox_log.ignore_output,
            )
        if result.timed_out:
            raise ServiceError(f"scorer exceeded the {self._timeout_seconds:g}s timeout")
        text = session.read_file(f"{call_dir}/{runner.OUTPUT_FILE}")
        if text is None:
            raise ServiceError(f"scorer sandbox failed (exit {result.exit_code}): {result.stderr or result.stdout}")
        output = json.loads(text)
        if self.usage is not None:
            self.usage.record(output.get("usage") or [])
        if output.get("error") is not None or output.get("score") is None:
            raise ServiceError(output.get("error") or "scorer returned no score.")
        side_info = {
            key: Image(url=value) if isinstance(value, str) and value.startswith("data:image/") else value
            for key, value in (output.get("side_info") or {}).items()
        }
        return float(output["score"]), side_info

    def close(self) -> None:
        """Close the box, if one is open."""
        with self._lock:
            if self._session is not None:
                self._session.close()
                self._session = None


def _build_scorer(spec: BlackboxScorer, *, job_id: str | None = None) -> JobScorer:
    """Build the scorer that a direct test run of ``run_job`` scores with.

    Args:
        spec: The test payload's scorer definition.
        job_id: Tags the python scorer's box with the job.

    Returns:
        A scorer over ``(candidate, case)``.
    """
    if spec.kind == "remote":
        return RemoteScorer(str(spec.url), secret=spec.secret, timeout_seconds=spec.timeout_seconds)
    runtime = current_sandbox_runtime()
    assert runtime is not None, "the package conftest binds a local sandbox runtime"
    return _SandboxScorer(
        str(spec.metric_code),
        runtime=runtime,
        gateway=scorer_gateway(spec.model, settings) if spec.model is not None else None,
        timeout_seconds=spec.timeout_seconds,
        job_id=job_id,
    )


class _RecordingScorer:
    """Wrap a job scorer and record every ``(candidate, case)`` it is asked to score."""

    def __init__(self, inner: Any) -> None:
        """Wrap ``inner``.

        Args:
            inner: The real job scorer.
        """
        self.inner = inner
        self.usage = inner.usage
        self.calls: list[tuple[Candidate, Any]] = []
        self._lock = threading.Lock()

    def __call__(self, candidate: Candidate, case: Any = None) -> tuple[float, dict[str, Any]]:
        """Record the call and score it with the wrapped scorer.

        Args:
            candidate: The version to score.
            case: The case, if any.

        Returns:
            The wrapped scorer's result.
        """
        with self._lock:
            self.calls.append((candidate, case))
        return self.inner(candidate, case)

    def close(self) -> None:
        """Close the wrapped scorer."""
        self.inner.close()


def _payload(**overrides: Any) -> BlackboxRunRequest:
    """Build a valid request around the vowel scorer.

    Args:
        **overrides: Fields to replace in the default payload.

    Returns:
        The validated request.
    """
    data: dict[str, Any] = {
        "seed_candidate": "hello world",
        "objective": "maximize vowel density",
        "scorer": {"kind": "python", "metric_code": VOWEL_SCORER_CODE},
        "cases": _CASES,
        "seed": 1,
        "budget": {"max_scorer_runs": 28},
        "strategy": {"mode": "single", "engine": BLACKBOX_ENGINE_BEST_OF_N},
        "reflection_model_config": {"name": "fake/model"},
        # Every run now passes the native proposer checks, which need a total spending budget.
        "max_cost_cents": 100,
    }
    data.update(overrides)
    # The engine and report tests keep the stored text shape: what they check does not depend on the target.
    return BlackboxRunRequest.model_validate(data, context=blackbox_models.STORED_PAYLOAD_CONTEXT)


def _run_native(
    payload: BlackboxRunRequest,
    *,
    artifact_id: str,
    progress_callback: Any = None,
    gepa_log_dir_path: str | None = None,
    repo_snapshot: dict[str, Any] | None = None,
) -> BlackboxRunResponse:
    """Run ``payload`` through :func:`service_mod.run_job` over its own python scorer.

    ``run_blackbox_optimization`` takes only a repository run, which needs a
    repository box (SKY-834). These tests check the engines, the final runs and
    the reports, so they build the scorer here and call the shared run path.

    Args:
        payload: The job.
        artifact_id: Job id.
        progress_callback: The job's progress sink, if any.
        gepa_log_dir_path: Workspace for engine state.
        repo_snapshot: Repository fields the run reads, for example its outcome target.

    Returns:
        The run's response, with the case split in its details.
    """
    validate_blackbox_payload(payload, verify_scorer=payload.execution_budget_id is None)
    cases = list(payload.cases or [])
    splits = service_mod.legacy_case_splits(cases, payload.seed, payload.split)
    case_split = (
        {service_mod.CASE_SPLIT_KEY: service_mod.case_split_positions(cases, splits, payload.seed)} if cases else {}
    )
    try:
        response = service_mod.run_job(
            service_mod.job_spec_from_payload(payload),
            _build_scorer(payload.scorer, job_id=artifact_id),
            splits,
            artifact_id=artifact_id,
            started=time.perf_counter(),
            progress_callback=progress_callback,
            gepa_log_dir_path=gepa_log_dir_path,
            repo_snapshot=repo_snapshot,
        )
    except BudgetReached as exc:
        if isinstance(exc.result, BlackboxRunResponse):
            exc.result.details.update(case_split)
        raise
    response.details.update(case_split)
    return response


# Every run builds its proposer options, which need a model gateway (SKY-728). The test deployment has none,
# and these text runs make no gateway call: the fake reflection model answers each proposal.
_TEST_GATEWAY = GatewayConfig(url="https://unused.example/v1", api_key="test-key")
_with_gateway = mock.patch.object(service_mod, "gateway_from_settings", mock.Mock(return_value=_TEST_GATEWAY))
_run = _with_gateway(_run_native)


@pytest.mark.parametrize("target", [{"kind": "text"}, {"kind": "agent", "model": "m"}])
def test_a_stored_text_or_agent_run_never_runs_again(target: dict[str, str], tmp_path: Path) -> None:
    """Refuse a stored text or agent run before any scorer or engine starts (SKY-834).

    Args:
        target: The retired target of the stored run.
        tmp_path: Workspace the refused run never uses.
    """
    with pytest.raises(ServiceError, match="Every run optimizes a repository"):
        run_blackbox_optimization(_payload(target=target), artifact_id="job-retired", gepa_log_dir_path=str(tmp_path))


@pytest.fixture
def fake_lm(monkeypatch: pytest.MonkeyPatch) -> FakeReflectionLM:
    """Swap the reflection model for the improving fake.

    Args:
        monkeypatch: Pytest fixture.

    Returns:
        The fake the service will use.
    """
    lm = FakeReflectionLM()
    monkeypatch.setattr(service_mod, "build_language_model", lambda config, *, disable_cache=False: lm)
    return lm


@pytest.fixture
def fake_native_proposers(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, EngineContext]]:
    """Replace paid native proposal generation while retaining upstream ensemble scheduling.

    Args:
        monkeypatch: Pytest fixture for native runtime and gateway replacements.

    Returns:
        Native invocations with the execution context received from the service.
    """
    invocations: list[tuple[str, EngineContext]] = []
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    monkeypatch.setattr(
        service_mod,
        "gateway_from_settings",
        lambda _settings: _TEST_GATEWAY,
    )

    def run_native(engine: str, task: Task, server: EvalServer, ctx: EngineContext) -> Result:
        """Score a deterministic native proposal against the real budgeted evaluator.

        Args:
            engine: Native engine selected by the upstream composition.
            task: Actual slice task passed by upstream.
            server: Slice budget and scorer bridge.
            ctx: Model, runtime and proposer budget passed by the service.

        Returns:
            Candidate-level aggregate evidence from the fake proposal.
        """
        invocations.append((engine, ctx))
        candidate = "aeioua" if engine == "autoresearch" else "aeiouaa"
        scores = []
        for example in task.cases or [None]:
            if server.remaining <= 0:
                break
            score, _ = server.evaluate(candidate, example)
            scores.append(score)
        return Result(
            best_candidate=candidate,
            best_score=sum(scores) / len(scores) if scores else 1.0,
            total_evals=server.used,
            metadata={"engine": engine},
        )

    # These engines run only on the worker engine loop (SKY-728), so each fake replaces the engine's whole run.
    for engine_class in (
        autoresearch_mod.AutoResearchEngine,
        shinka_evolve_mod.ShinkaEvolveEngine,
    ):
        monkeypatch.setattr(
            engine_class, "run", lambda self, task, server, ctx: run_native(self.name, task, server, ctx)
        )
    return invocations


def test_run_scores_baseline_and_best_in_a_separate_final_run(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """A single best_of_n run improves the seed and reports the final run, lanes, usage and reflection timing."""
    sink: list[tuple[str, dict[str, Any]]] = []

    response = _run(
        _payload(),
        artifact_id="job-1",
        progress_callback=lambda e, m: sink.append((e, m)),
        gepa_log_dir_path=str(tmp_path),
    )

    assert response.optimizer_name == BLACKBOX_ENGINE_BEST_OF_N
    assert response.engine_used == BLACKBOX_ENGINE_BEST_OF_N
    assert response.strategy_mode == "single"
    assert response.split_counts is not None
    assert (response.split_counts.train, response.split_counts.val, response.split_counts.test) == (7, 2, 1)
    assert response.case_count == 1
    assert response.final_scorer_runs == 2 * (2 + 1)
    assert response.baseline_val_score == pytest.approx(3 / 11)
    assert response.best_val_score == 1.0
    assert response.seed_candidate == "hello world"
    assert response.best_candidate == "aeiou"
    assert response.baseline_score == pytest.approx(3 / 11)
    assert response.best_score == 1.0
    assert response.metric_improvement == pytest.approx(1 - 3 / 11)
    assert response.regression_guard_applied is False
    assert response.total_scorer_runs <= 28
    assert [(lane.engine, lane.phase, lane.status) for lane in response.lanes] == [
        (BLACKBOX_ENGINE_BEST_OF_N, "single", "completed")
    ]
    assert response.total_tokens == 15 * len(fake_lm.history)
    assert [(u.model, u.input_tokens, u.output_tokens) for u in response.usage_by_model] == [
        ("fake/model", 10 * len(fake_lm.history), 5 * len(fake_lm.history))
    ]
    assert response.lm_activity is not None
    assert response.lm_activity.generation == {}
    reflection_stats = response.lm_activity.reflection["training"]
    assert reflection_stats.calls == len(fake_lm.history)
    assert reflection_stats.avg_response_time_ms is not None
    assert response.optimization_metadata["budget"] == {
        "max_scorer_runs": 28,
        "max_iterations": None,
    }
    assert response.optimization_metadata["target"]["kind"] == "text"
    assert response.details["optimizer_best_score"] == 1.0
    assert response.details["n_samples"] == len(fake_lm.history)
    assert response.details["n_parse_failures"] == 0

    events = [event for event, _ in sink]
    assert events[-3:] == [PROGRESS_EVALUATION_STARTED, PROGRESS_BASELINE, PROGRESS_OPTIMIZED]
    assert PROGRESS_LANE_STARTED in events
    assert PROGRESS_LANE_COMPLETED in events
    assert PROGRESS_LANE_HANDOFF not in events
    baseline_event = next(m for e, m in sink if e == PROGRESS_BASELINE)
    assert baseline_event[DETAIL_BASELINE] == pytest.approx(3 / 11)
    optimized_event = next(m for e, m in sink if e == PROGRESS_OPTIMIZED)
    assert optimized_event[DETAIL_OPTIMIZED] == 1.0
    optimizer_events = [m for e, m in sink if e == PROGRESS_OPTIMIZER]
    assert optimizer_events
    assert optimizer_events[-1][TQDM_TOTAL_KEY] == 28
    assert optimizer_events[-1][TQDM_N_KEY] == response.total_scorer_runs


@pytest.mark.parametrize(
    "strategy",
    [
        {"mode": "auto"},
        {"mode": "single", "engine": "gepa"},
        {"mode": "single", "engine": "best_of_n"},
        {"mode": "single", "engine": "autoresearch"},
        {"mode": "single", "engine": "shinka_evolve"},
    ],
)
@pytest.mark.parametrize(
    "answer",
    ['{"score": 0.8}', '{"score": 0.8, "scores": {"a": {"score": 0.5}}}'],
)
def test_a_metric_without_feedback_completes_and_warns_once(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    fake_native_proposers: list[tuple[str, EngineContext]],
    strategy: dict[str, str],
    answer: str,
) -> None:
    """A metric with no feedback finishes the run on every engine, and the run log warns one time (SKY-769).

    Args:
        fake_lm: Metered model fake used by the in-process engines.
        tmp_path: Per-test artifact directory.
        caplog: Pytest log capture.
        fake_native_proposers: Native engines without paid model calls.
        strategy: The engine or recipe that runs.
        answer: The metric answer, with no feedback, with or without named scores.
    """
    payload = _payload(
        strategy=strategy,
        budget={"max_scorer_runs": 24},
        max_cost_cents=100,
        scorer={"kind": "python", "metric_code": f"def score(candidate, case=None):\n    return {answer}\n"},
    )

    with caplog.at_level(logging.WARNING, logger="core.service_gateway.optimization.blackbox.protocol"):
        response = _run(payload, artifact_id="job-1", gepa_log_dir_path=str(tmp_path))

    assert response.best_score == pytest.approx(0.8)
    assert response.total_scorer_runs > 1
    assert [record.getMessage() for record in caplog.records].count(NO_FEEDBACK_WARNING) == 1


_TRAIN_ONLY = {"train": 1.0, "val": 0.0, "test": 0.0}
_BEST_OF_N = {"mode": "single", "engine": "best_of_n"}


# Every engine runs train only; the other splits run on one engine, as the split is made before any engine starts.
@pytest.mark.parametrize(
    ("strategy", "split", "counts"),
    [
        ({"mode": "auto"}, _TRAIN_ONLY, (10, 0, 0)),
        ({"mode": "single", "engine": "gepa"}, _TRAIN_ONLY, (10, 0, 0)),
        (_BEST_OF_N, _TRAIN_ONLY, (10, 0, 0)),
        ({"mode": "single", "engine": "autoresearch"}, _TRAIN_ONLY, (10, 0, 0)),
        ({"mode": "single", "engine": "shinka_evolve"}, _TRAIN_ONLY, (10, 0, 0)),
        (_BEST_OF_N, {"train": 0.0, "val": 1.0, "test": 0.0}, (10, 0, 0)),
        (_BEST_OF_N, {"train": 0.0, "val": 0.0, "test": 1.0}, (10, 0, 0)),
        (_BEST_OF_N, {"train": 0.5, "val": 0.3, "test": 0.2}, (5, 3, 2)),
    ],
)
def test_every_engine_runs_the_requests_split(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    fake_native_proposers: list[tuple[str, EngineContext]],
    strategy: dict[str, str],
    split: dict[str, float],
    counts: tuple[int, int, int],
) -> None:
    """Every engine runs the request's split; a split with no held-out cases runs on train alone (SKY-1196).

    Args:
        fake_lm: Metered model fake used by the in-process engines.
        tmp_path: Per-test artifact directory.
        fake_native_proposers: Native engines without paid model calls.
        strategy: The engine or recipe that runs.
        split: The request's train, validation and test fractions.
        counts: The train, validation and test case counts the run reports.
    """
    payload = _payload(strategy=strategy, budget={"max_scorer_runs": 24}, max_cost_cents=100, split=split)

    response = _run(payload, artifact_id="job-split", gepa_log_dir_path=str(tmp_path))

    assert response.split_counts is not None
    assert (response.split_counts.train, response.split_counts.val, response.split_counts.test) == counts
    assert response.split_counts.held_out is (counts[2] > 0)
    assert response.case_count == (counts[2] or counts[0])


def test_a_limit_below_one_best_of_n_attempt_stops_the_run(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """A run that cannot finish one attempt says so, and does not end as a success that changed nothing.

    Args:
        fake_lm: Metered model fake used by the in-process engines.
        tmp_path: Per-test artifact directory.
    """
    payload = _payload(strategy=_BEST_OF_N, budget={"max_scorer_runs": 9}, max_cost_cents=100, split=_TRAIN_ONLY)

    with pytest.raises(
        ServiceError, match="Best-of-N needs at least 10 scorer runs for one attempt, and the limit is 9"
    ):
        _run(payload, artifact_id="job-low", gepa_log_dir_path=str(tmp_path))


def test_auto_run_hands_off_between_engines(
    fake_lm: FakeReflectionLM, tmp_path: Path, fake_native_proposers: list[tuple[str, EngineContext]]
) -> None:
    """Run every upstream exploration lane before the GEPA continuation.

    Args:
        fake_lm: Metered model fake used by the real in-process implementations.
        tmp_path: Per-test artifact directory.
        fake_native_proposers: Captured native invocations without paid model calls.
    """
    sink: list[tuple[str, dict[str, Any]]] = []

    response = _run_native(
        _payload(strategy={"mode": "auto"}, budget={"max_scorer_runs": 24}, max_cost_cents=100),
        artifact_id="job-2",
        progress_callback=lambda e, m: sink.append((e, m)),
        gepa_log_dir_path=str(tmp_path),
    )

    assert response.optimizer_name == "auto"
    assert response.strategy_mode == "auto"
    assert {(lane.engine, lane.phase) for lane in response.lanes[:3]} == {
        ("gepa", "explore"),
        ("autoresearch", "explore"),
        ("shinka_evolve", "explore"),
    }
    assert (response.lanes[-1].engine, response.lanes[-1].phase) == ("gepa", "continue")
    assert response.engine_used == "gepa"
    assert {engine for engine, _ in fake_native_proposers} == {
        "autoresearch",
        "shinka_evolve",
    }
    shinka = next(ctx.native_options for engine, ctx in fake_native_proposers if engine == "shinka_evolve")
    assert [route["model"] for route in shinka.shinka_models] == ["fake/model"]
    assert shinka.shinka == BlackboxShinkaSettings().model_dump()
    assert all(ctx.native_options.model == "fake/model" for _, ctx in fake_native_proposers)
    assert all(ctx.native_options.runtime == "vercel" for _, ctx in fake_native_proposers)
    assert all(ctx.native_options.max_token_cost > 0 for _, ctx in fake_native_proposers)
    assert response.total_scorer_runs <= 24
    assert response.best_score >= response.baseline_score
    handoffs = [m for e, m in sink if e == PROGRESS_LANE_HANDOFF]
    assert len(handoffs) == 1
    assert handoffs[0]["to_engine"] == "gepa"


@pytest.mark.parametrize(("outcome", "stop_at"), [({"target": 0.9, "require": {}}, 0.9), (None, None)])
def test_native_proposers_stop_at_the_outcome_target(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    fake_native_proposers: list[tuple[str, EngineContext]],
    outcome: dict[str, Any] | None,
    stop_at: float | None,
) -> None:
    """The snapshot's ``[outcome] target`` is every engine's stop score; with no target there is none (SKY-691)."""
    _run_native(
        _payload(strategy={"mode": "auto"}, budget={"max_scorer_runs": 24}, max_cost_cents=100),
        artifact_id="job-target",
        gepa_log_dir_path=str(tmp_path),
        repo_snapshot=None if outcome is None else {"outcome": outcome},
    )

    assert fake_native_proposers
    assert all(ctx.stop_at_score == stop_at for _, ctx in fake_native_proposers)


@pytest.mark.parametrize(
    ("outcome", "stop_at"),
    [(None, 0.9), ({"target": None, "require": {}}, 0.9), ({"target": 0.8, "require": {}}, 0.8)],
)
def test_a_stored_run_keeps_its_retired_stop_score_unless_the_file_sets_a_target(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    fake_native_proposers: list[tuple[str, EngineContext]],
    outcome: dict[str, Any] | None,
    stop_at: float,
) -> None:
    """A run stored with ``budget.stop_at_score`` keeps it as the stop score; a file target wins (SKY-691)."""
    stored = _payload(strategy={"mode": "auto"}, budget={"max_scorer_runs": 24}, max_cost_cents=100).model_dump()
    stored["budget"]["stop_at_score"] = 0.9
    payload = BlackboxRunRequest.model_validate(stored, context=blackbox_models.STORED_PAYLOAD_CONTEXT)

    _run_native(
        payload,
        artifact_id="job-legacy-stop",
        gepa_log_dir_path=str(tmp_path),
        repo_snapshot=None if outcome is None else {"outcome": outcome},
    )

    assert fake_native_proposers
    assert all(ctx.stop_at_score == stop_at for _, ctx in fake_native_proposers)


def test_the_search_stops_when_the_score_reaches_the_outcome_target(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """A target that an early proposal reaches ends the search before the scorer-run cap does (SKY-691)."""
    full = _run(_payload(), artifact_id="job-full", gepa_log_dir_path=str(tmp_path / "full"))
    stopped = _run(
        _payload(),
        artifact_id="job-stop",
        gepa_log_dir_path=str(tmp_path / "stop"),
        repo_snapshot={"outcome": {"target": 0.5, "require": {}}},
    )

    assert stopped.total_scorer_runs < full.total_scorer_runs


def test_byok_reflection_budget_does_not_limit_model_calls(
    fake_lm: FakeReflectionLM, tmp_path: Path, fake_native_proposers: list[tuple[str, EngineContext]]
) -> None:
    """Allow BYOK reflection with a spending limit without a fee-based model cap."""
    _run_native(
        _payload(
            strategy={"mode": "auto"},
            budget={"max_scorer_runs": 24},
            max_cost_cents=100,
            execution_budget_id="fixture",
            reflection_model_config={"name": "fake/model", "token_source": "byok"},
        ),
        artifact_id="job-byok",
        gepa_log_dir_path=str(tmp_path),
    )
    assert fake_native_proposers
    assert all(ctx.native_options.max_token_cost is None for _, ctx in fake_native_proposers)


def test_native_proposers_receive_the_reflection_reasoning_effort(
    fake_lm: FakeReflectionLM, tmp_path: Path, fake_native_proposers: list[tuple[str, EngineContext]]
) -> None:
    """The effort chosen for the optimization model passes validation and reaches every native proposer."""
    _run_native(
        _payload(
            strategy={"mode": "auto"},
            budget={"max_scorer_runs": 24},
            max_cost_cents=100,
            reflection_model_config={"name": "fake/model", "extra": {"reasoning_effort": "high"}},
        ),
        artifact_id="job-effort",
        gepa_log_dir_path=str(tmp_path),
    )
    assert fake_native_proposers
    assert all(ctx.native_options.reasoning_effort == "high" for _, ctx in fake_native_proposers)


def test_native_proposers_keep_the_default_effort_without_a_choice(
    fake_lm: FakeReflectionLM, tmp_path: Path, fake_native_proposers: list[tuple[str, EngineContext]]
) -> None:
    """A run with no chosen effort hands the native proposers none."""
    _run_native(
        _payload(strategy={"mode": "auto"}, budget={"max_scorer_runs": 24}, max_cost_cents=100),
        artifact_id="job-no-effort",
        gepa_log_dir_path=str(tmp_path),
    )
    assert fake_native_proposers
    assert all(ctx.native_options.reasoning_effort is None for _, ctx in fake_native_proposers)


def test_legacy_auto_byok_reflection_with_cost_limit(
    fake_lm: FakeReflectionLM, tmp_path: Path, fake_native_proposers: list[tuple[str, EngineContext]]
) -> None:
    """Run Auto with uncapped BYOK reflection and a legacy cost limit."""
    payload = _payload(
        strategy={"mode": "auto"},
        budget={"max_scorer_runs": 24},
        max_cost_cents=100,
        reflection_model_config={"name": "fake/model", "token_source": "byok"},
    )
    assert not payload.execution_budget_id
    response = _run_native(payload, artifact_id="legacy-auto-byok", gepa_log_dir_path=str(tmp_path))
    assert response.strategy_mode == "auto"
    assert fake_native_proposers
    assert all(ctx.native_options.max_token_cost is not None for _, ctx in fake_native_proposers)


@pytest.mark.parametrize("source", ["byok", "managed"])
def test_legacy_judge_source_controls_budget(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """Exclude only BYOK judge usage from the legacy ceiling."""
    usage = ScorerUsage("openai/gpt-4o-mini")

    class Scorer:
        """Provide a fake judge ledger."""

        def __init__(self) -> None:
            """Attach usage."""
            self.usage = usage

        def __call__(self, candidate: Candidate, case: Any = None) -> tuple[float, dict[str, Any]]:
            """Score without network access."""
            return vowel_scorer(candidate, case)

        def close(self) -> None:
            """Close the scorer."""

    def strategy(_strategy: Any, _task: Task, _server: EvalServer, ctx: EngineContext, *_args: Any, **_kwargs: Any):
        """Check the ceiling after judge usage."""
        usage.record([{"prompt_tokens": 2000000, "completion_tokens": 2000000}])
        if source == "byok":
            service_mod.dspy.settings.callbacks[0]._check()
            ctx.check_budget()
        else:
            with pytest.raises(BudgetReached):
                service_mod.dspy.settings.callbacks[0]._check()
            with pytest.raises(BudgetReached):
                ctx.check_budget()
        return Result(best_candidate="hello world", best_score=0.5, total_evals=0), []

    monkeypatch.setitem(globals(), "_build_scorer", lambda *args, **kwargs: Scorer())
    monkeypatch.setattr(service_mod, "run_strategy", strategy)
    _run(
        _payload(
            max_cost_cents=100,
            scorer={
                "kind": "python",
                "metric_code": VOWEL_SCORER_CODE,
                "model": {"name": "openai/gpt-4o-mini", "token_source": source},
            },
        ),
        artifact_id="judge",
        gepa_log_dir_path=str(tmp_path),
    )


def test_legacy_byok_reflection_keeps_managed_scorer_budget(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exclude BYOK reflection while stopping managed scorer spend at the cap."""
    usage = ScorerUsage("openai/gpt-4o-mini")

    class ManagedScorer:
        """Supply a managed scorer ledger to the legacy run."""

        def __init__(self) -> None:
            """Bind the managed usage ledger."""
            self.usage = usage

        def __call__(self, candidate: Candidate, case: Any = None) -> tuple[float, dict[str, Any]]:
            """Score the candidate without a network call."""
            return vowel_scorer(candidate, case)

        def close(self) -> None:
            """Close the scorer."""

    def strategy(_strategy: Any, _task: Task, _server: EvalServer, ctx: EngineContext, *_args: Any, **_kwargs: Any):
        """Exercise the callback and boundary checks with each usage source."""
        callback = service_mod.dspy.settings.callbacks[0]
        fake_lm.history.append({"usage": {"prompt_tokens": 1000000, "completion_tokens": 1000000}})
        callback._check()
        ctx.check_budget()
        assert ctx.remaining_cost_usd() > 0
        usage.record([{"prompt_tokens": 1000000, "completion_tokens": 1000000}])
        assert ctx.remaining_cost_usd() == 0
        with pytest.raises(BudgetReached):
            callback._check()
        with pytest.raises(BudgetReached):
            ctx.check_budget()
        return Result(best_candidate="hello world", best_score=0.5, total_evals=0), []

    monkeypatch.setitem(globals(), "_build_scorer", lambda *args, **kwargs: ManagedScorer())
    monkeypatch.setattr(service_mod, "run_strategy", strategy)
    _run(
        _payload(
            max_cost_cents=1,
            reflection_model_config={"name": "fake/model", "token_source": "byok"},
            scorer={"kind": "python", "metric_code": VOWEL_SCORER_CODE, "model": {"name": "openai/gpt-4o-mini"}},
        ),
        artifact_id="legacy-mixed-budget",
        gepa_log_dir_path=str(tmp_path),
    )


def test_legacy_byok_reflection_counts_managed_native_model(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_native_proposers: list[tuple[str, EngineContext]],
) -> None:
    """Count a managed native model without counting BYOK primary usage."""

    def strategy(_strategy: Any, _task: Task, _server: EvalServer, ctx: EngineContext, *_args: Any, **_kwargs: Any):
        """Check the budget after each native model's usage arrives."""
        ctx.native_options.usage_by_model["openai/gpt-4o-mini"] = {
            "prompt_tokens": 1000000,
            "completion_tokens": 1000000,
        }
        ctx.check_budget()
        ctx.native_options.usage_by_model["openai/gpt-4o"] = {
            "prompt_tokens": 1000000,
            "completion_tokens": 1000000,
        }
        with pytest.raises(BudgetReached):
            ctx.check_budget()
        return Result(best_candidate="hello world", best_score=0.5, total_evals=0), []

    monkeypatch.setattr(service_mod, "run_strategy", strategy)
    _run_native(
        _payload(
            strategy={"mode": "single", "engine": "shinka_evolve"},
            max_cost_cents=1,
            reflection_model_config={"name": "openai/gpt-4o-mini", "token_source": "byok"},
            extra_reflection_model_configs=[{"name": "openai/gpt-4o", "token_source": "managed"}],
        ),
        artifact_id="legacy-mixed-native-budget",
        gepa_log_dir_path=str(tmp_path),
    )


def test_regression_guard_restores_the_seed(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A winner that scores below the starting point in the final run is discarded."""
    monkeypatch.setattr(
        service_mod,
        "run_strategy",
        lambda strategy, task, server, ctx, cb=None, *, caps=None: (
            Result(best_candidate="xyz", best_score=0.0, total_evals=0),
            [],
        ),
    )

    response = _run(_payload(), artifact_id="job-3", gepa_log_dir_path=str(tmp_path))

    assert response.regression_guard_applied is True
    assert response.best_candidate == "hello world"
    assert response.best_score == response.baseline_score
    assert response.metric_improvement == 0.0
    assert response.engine_used == BLACKBOX_ENGINE_BEST_OF_N


_OLD_JUDGE_KEY_CODE = """
def score(candidate, case=None):
    if candidate == "xyz":
        return {"score": 0.0, "feedback": "rule broken", "illegal_approach": {"rule": "r1", "reason": "cheats"}}
    return {"score": -3.2, "feedback": "legal"}
"""


def test_a_judge_key_in_the_metric_answer_is_an_error(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A metric's own ``illegal_approach`` key is an error, so it never prunes the final selection (SKY-349, SKY-769)."""
    monkeypatch.setattr(
        service_mod,
        "run_strategy",
        lambda strategy, task, server, ctx, cb=None, *, caps=None: (
            Result(best_candidate="xyz", best_score=0.0, total_evals=0),
            [],
        ),
    )

    with pytest.raises(ServiceError, match="unknown key `illegal_approach`"):
        _run(
            _payload(scorer={"kind": "python", "metric_code": _OLD_JUDGE_KEY_CODE}),
            artifact_id="job-3b",
            gepa_log_dir_path=str(tmp_path),
        )


_ALWAYS_CRASHING_CASE_CODE = """
def score(candidate, case=None):
    if case and case.get("i") == 1:
        raise IndexError("edge case")
    return {"score": 1.0 if candidate == "better" else 0.5, "feedback": "ok"}
"""


def test_a_case_that_crashes_for_every_version_publishes_the_seed(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When one case crashes for every version, each version has a metric_error, so the seed stays (SKY-367).

    This pins a known coverage gap: the search still ranks by the scored
    cases, but final selection excludes every version with a metric_error.
    """
    cases = [{"i": 0}, {"i": 1}]

    def search(
        strategy: object, task: object, server: EvalServer, ctx: object, cb: object = None, *, caps: object = None
    ) -> tuple[Result, list[object]]:
        """Score a better version on every case and return it."""
        for case in cases:
            server.evaluate("better", case)
        return Result(best_candidate="better", best_score=1.0, total_evals=server.used), []

    monkeypatch.setattr(service_mod, "run_strategy", search)

    response = _run(
        _payload(scorer={"kind": "python", "metric_code": _ALWAYS_CRASHING_CASE_CODE}, cases=cases),
        artifact_id="job-3f",
        gepa_log_dir_path=str(tmp_path),
    )

    assert response.best_candidate == "hello world"
    assert response.best_score == response.baseline_score == 0.5


def test_seedless_run_without_cases_scores_the_version_alone(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """Without a starting point or cases there is no baseline and the scorer sees ``case=None``."""
    response = _run(
        _payload(seed_candidate=None, cases=None, budget={"max_scorer_runs": 3}),
        artifact_id="job-4",
        gepa_log_dir_path=str(tmp_path),
    )

    assert response.seed_candidate is None
    assert response.baseline_score is None
    assert response.metric_improvement is None
    assert response.case_count == 0
    assert response.case_results == []
    assert response.final_scorer_runs == 1
    assert response.best_feedback == "5 vowel(s)"
    assert response.best_candidate == "aeiou"
    assert response.best_score == 1.0


def test_run_fails_when_the_scorer_rejects_the_starting_point(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """A scorer that raises on the seed fails the job with a clear message."""
    payload = _payload(scorer={"kind": "python", "metric_code": "def score(c, case=None): raise KeyError('nope')"})

    with pytest.raises(ServiceError, match="scorer failed on the starting point: KeyError: 'nope'"):
        _run(payload, artifact_id="job-5", gepa_log_dir_path=str(tmp_path))


def test_validate_payload_checks_engine_and_scorer_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """Validation rejects unavailable engines and unloadable scorer code, and passes clean payloads."""
    checked: list[str] = []
    monkeypatch.setattr(service_mod, "validate_scorer_code", lambda code, entrypoint, entry_known: checked.append(code))
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: "missing runtime")

    validate_blackbox_payload(_payload(max_cost_cents=100))
    assert checked == [VOWEL_SCORER_CODE]

    with pytest.raises(ServiceError, match="not available"):
        validate_blackbox_payload(_payload(strategy={"mode": "single", "engine": "autoresearch"}, max_cost_cents=100))

    remote = _payload(scorer={"kind": "remote", "url": "https://scorer.example"}, max_cost_cents=100)
    checked.clear()
    validate_blackbox_payload(remote)
    assert checked == []


@pytest.mark.parametrize(
    ("metric", "checked"),
    [
        ('entry = "metric.py:grade"', [("grade", "grade", True)]),
        ('entry = "metric.py:score"', [("grade", "score", True)]),
        ('files = ["eval"]\nentry = ["bash", "eval/metric.sh"]', []),
        (None, [("grade", None, False)]),
    ],
)
def test_validate_payload_checks_the_function_the_draft_metric_entry_names(
    monkeypatch: pytest.MonkeyPatch, metric: str | None, checked: list[tuple[str, str | None, bool]]
) -> None:
    """Load the draft's ``[metric] entry`` function, and leave a command entry to the setup check (SKY-738).

    Args:
        monkeypatch: Pytest fixture that records the scorer check.
        metric: The draft's ``[metric]`` table body, or ``None`` for no draft ascent.toml.
        checked: The expected ``(code, entrypoint, entry_known)`` calls of the scorer check.
    """
    calls: list[tuple[str, str | None, bool]] = []
    monkeypatch.setattr(
        service_mod,
        "validate_scorer_code",
        lambda code, entrypoint, entry_known: calls.append((code, entrypoint, entry_known)),
    )
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    repo: dict[str, Any] = {"repository": "octo/hello", "branch": "main", "editable_paths": ["src/"]}
    if metric is not None:
        repo["draft_files"] = {"ascent.toml": f'version = 1\n\n[run]\nentry = ["pytest"]\n\n[metric]\n{metric}\n'}
    payload = BlackboxRunRequest.model_validate(
        _repo_request(
            scorer={"kind": "python", "metric_code": "grade"},
            target={"kind": "repo", "repo": repo},
            strategy={"mode": "single", "engine": BLACKBOX_ENGINE_GEPA},
            max_cost_cents=100,
        )
    )

    validate_blackbox_payload(payload)

    assert calls == checked


def test_validate_payload_leaves_the_repository_metric_entry_to_the_setup_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a draft ascent.toml, a missing ``score`` does not block, but a syntax error does (SKY-738)."""
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)

    def payload(code: str) -> BlackboxRunRequest:
        """Build a repository request with no draft ascent.toml.

        Args:
            code: The metric code.

        Returns:
            The request.
        """
        return BlackboxRunRequest.model_validate(
            _repo_request(
                scorer={"kind": "python", "metric_code": code},
                target={
                    "kind": "repo",
                    "repo": {"repository": "octo/hello", "branch": "main", "editable_paths": ["src/"]},
                },
                strategy={"mode": "single", "engine": BLACKBOX_ENGINE_GEPA},
                max_cost_cents=100,
            )
        )

    validate_blackbox_payload(
        payload("def helper(x):\n    return x\n\ndef grade(candidate, case=None):\n    return 1.0\n")
    )
    with pytest.raises(ServiceError, match="syntax error"):
        validate_blackbox_payload(payload("def !!!"))


def test_validate_payload_surfaces_sandbox_errors() -> None:
    """Broken scorer code is caught by the real sandbox before the job is queued."""
    with pytest.raises(ServiceError, match="must define a function named 'score"):
        validate_blackbox_payload(_payload(scorer={"kind": "python", "metric_code": "x = 1"}, max_cost_cents=100))


def test_protected_contract_validation_never_loads_authored_scorer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep executable scorer verification inside the protected runtime's actual readiness check."""

    def forbid(_code: str, entrypoint: str | None, entry_known: bool) -> None:
        """Reject scorer execution in contract-only validation."""
        pytest.fail("The protected parent must not execute authored scorer code.")

    monkeypatch.setattr(service_mod, "validate_scorer_code", forbid)
    validate_blackbox_payload(
        _payload(scorer={"kind": "python", "metric_code": "x = 1"}, max_cost_cents=100), verify_scorer=False
    )


_JUDGE_SCORER_CODE = "def score(candidate, case=None):\n    return {'score': float(llm(candidate, case['target'])), 'feedback': 'judged'}\n"


@pytest.mark.parametrize(
    "strategy",
    [
        {"mode": "auto"},
        {"mode": "single", "engine": "autoresearch"},
        {"mode": "single", "engine": "shinka_evolve"},
    ],
)
def test_unavailable_native_recipe_fails_before_building_a_scorer(
    monkeypatch: pytest.MonkeyPatch, strategy: dict[str, str]
) -> None:
    """Reject unavailable native execution before a baseline or any paid setup starts.

    Args:
        monkeypatch: Pytest fixture for deterministic runtime capabilities.
        strategy: Recipe requiring native proposals.
    """
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: "missing runtime")

    def unexpected_scorer(*args: Any, **kwargs: Any) -> None:
        """Fail if scorer construction starts for a rejected recipe.

        Args:
            *args: Unexpected scorer arguments.
            **kwargs: Unexpected scorer options.
        """
        pytest.fail("Scorer was constructed before native execution was validated")

    monkeypatch.setattr(service_mod, "RemoteScorer", unexpected_scorer)
    payload = _payload(
        strategy=strategy,
        max_cost_cents=100,
        target={"kind": "repo", "repo": {"repository": "o/r", "editable_paths": ["src"]}},
    )

    with pytest.raises(ServiceError, match="missing runtime"):
        run_blackbox_optimization(
            payload,
            artifact_id="invalid-native",
            evaluator_route={"token": "route"},
            repo_snapshot={"chunks": ["chunk"]},
        )


@pytest.mark.parametrize(
    "strategy",
    [
        {"mode": "auto"},
        {"mode": "single", "engine": "gepa"},
        {"mode": "single", "engine": "best_of_n"},
        {"mode": "single", "engine": "autoresearch"},
    ],
)
@pytest.mark.parametrize("cases", [None, _CASES[:1], _CASES])
def test_every_engine_accepts_zero_one_or_many_cases(
    monkeypatch: pytest.MonkeyPatch, strategy: dict[str, str], cases: list[dict[str, Any]] | None
) -> None:
    """No engine asks for a minimum number of cases any more.

    Args:
        monkeypatch: Pytest fixture for deterministic runtime capabilities.
        strategy: The engine or recipe being validated.
        cases: No cases, one case, or many.
    """
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    monkeypatch.setattr(service_mod, "validate_scorer_code", lambda _code, entrypoint, entry_known: None)

    validate_blackbox_payload(_payload(strategy=strategy, max_cost_cents=100, cases=cases))


def test_combined_usage_preserves_distinct_native_model_keys() -> None:
    """Merge shared model usage while retaining tokens from other native model identities."""
    lm = FakeReflectionLM(model="fake/model")
    lm("reflection")
    native = NativeOptions(
        runtime="vercel",
        model="fake/model",
        gateway=GatewayConfig(url="https://unused.example/v1", api_key="test-key"),
        max_token_cost=1.0,
        usage_by_model={
            "fake/model": {"prompt_tokens": 3, "completion_tokens": 1},
            "native/other-model": {"prompt_tokens": 7, "completion_tokens": 2},
        },
    )

    assert {row.model: (row.input_tokens, row.output_tokens) for row in service_mod._combined_usage([lm], native)} == {
        "fake/model": (13, 6),
        "native/other-model": (7, 2),
    }
    assert native.usage_by_model["fake/model"] == {"prompt_tokens": 3, "completion_tokens": 1}


@pytest.mark.parametrize(
    "strategy",
    [
        {"mode": "auto"},
        {"mode": "single", "engine": "autoresearch"},
        {"mode": "single", "engine": "gepa"},
        {"mode": "single", "engine": "best_of_n"},
    ],
)
@pytest.mark.parametrize(
    "model_options",
    [
        {"temperature": 0.2},
        {"max_tokens": 4096},
        {"base_url": "https://models.example/v1"},
        {"extra": {"top_p": 0.9}},
        {"extra": {"reasoning_effort": "high$(id)"}},
    ],
    ids=["temperature", "max-tokens", "base-url", "extra", "unknown-effort"],
)
def test_native_model_controls_are_rejected_for_every_engine(
    monkeypatch: pytest.MonkeyPatch, strategy: dict[str, str], model_options: dict[str, Any]
) -> None:
    """Reject model knobs that the native proposer cannot honor: every engine runs it (SKY-834).

    Args:
        monkeypatch: Pytest fixture for deterministic runtime capabilities.
        strategy: Recipe whose model controls are validated.
        model_options: Explicit sampler or routing options on the submitted model.
    """
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    payload = _payload(
        strategy=strategy,
        max_cost_cents=100,
        scorer={"kind": "remote", "url": "https://scorer.example"},
        reflection_model_config={"name": "fake/model", **model_options},
    )

    with pytest.raises(ServiceError, match="custom sampling and routing settings are unsupported"):
        validate_blackbox_payload(payload)


@pytest.mark.parametrize("strategy", [{"mode": "auto"}, {"mode": "single", "engine": "autoresearch"}])
@pytest.mark.parametrize(
    ("declared", "effort", "accepted"),
    [
        (("low", "high"), "max", False),
        (("low", "high"), "high", True),
        (("low", "high"), None, True),
        (("low", "high"), "", True),
        (None, "max", True),
        (None, "", True),
    ],
    ids=["unsupported", "supported", "default", "empty", "undeclared", "empty-undeclared"],
)
def test_submit_checks_the_effort_against_the_proposer_harness(
    monkeypatch: pytest.MonkeyPatch,
    strategy: dict[str, str],
    declared: tuple[str, ...] | None,
    effort: str | None,
    accepted: bool,
) -> None:
    """Refuse at submit an effort level the proposer harness does not declare, before any paid work.

    Args:
        monkeypatch: Pytest fixture that swaps the registry entry and runtime capabilities.
        strategy: Auto or a single native engine; both run the proposer harness.
        declared: The harness's supported levels; ``None`` declares no list.
        effort: The chosen effort level; ``None`` or an empty string keeps the harness default.
        accepted: Whether the submission passes validation.
    """
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    monkeypatch.setitem(REGISTRY, "fake", replace(REGISTRY["codex"], id="fake", supported_efforts=declared))
    monkeypatch.setattr(blackbox_models, "BLACKBOX_HARNESSES", (*BLACKBOX_HARNESSES, "fake"))
    extra = {"reasoning_effort": effort} if effort is not None else {}
    payload = _payload(
        strategy=strategy,
        max_cost_cents=100,
        scorer={"kind": "remote", "url": "https://scorer.example"},
        reflection_model_config={"name": "fake/model", "extra": extra},
        proposer={"harness": "fake"},
    )

    if accepted:
        validate_blackbox_payload(payload)
    else:
        with pytest.raises(ServiceError, match="fake proposer does not support the 'max' effort level"):
            validate_blackbox_payload(payload)


@pytest.mark.parametrize(
    ("harness", "effort", "accepted"),
    [
        ("antigravity_sdk", "none", False),
        ("antigravity_sdk", "max", False),
        ("antigravity_sdk", "minimal", True),
        ("antigravity_sdk", "xhigh", True),
        ("pi", "max", True),
        ("prime", "xhigh", True),
        ("code_puppy", "minimal", True),
        ("openhands_sdk", "none", True),
    ],
)
def test_submit_checks_the_effort_against_the_real_harness_spec(
    monkeypatch: pytest.MonkeyPatch, harness: str, effort: str, accepted: bool
) -> None:
    """Refuse at submit a level the built-in harness spec does not declare (SKY-590).

    Args:
        monkeypatch: Pytest fixture that swaps the runtime capabilities.
        harness: A built-in proposer harness.
        effort: The chosen effort level.
        accepted: Whether the submission passes validation.
    """
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    payload = _payload(
        strategy={"mode": "auto"},
        max_cost_cents=100,
        scorer={"kind": "remote", "url": "https://scorer.example"},
        reflection_model_config={"name": "fake/model", "extra": {"reasoning_effort": effort}},
        proposer={"harness": harness},
    )

    if accepted:
        validate_blackbox_payload(payload)
    else:
        with pytest.raises(ServiceError, match=f"{harness} proposer does not support the '{effort}' effort level"):
            validate_blackbox_payload(payload)


def test_scorer_llm_usage_is_billed_with_the_run(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scorer's ``llm()`` reaches the chosen model through the gateway, and its tokens land in the run's usage."""
    chosen: list[str] = []
    with FakeGateway(reply="0.5", usage=(3, 1)) as judge:

        def fake_gateway(config: Any, settings: Any) -> ScorerGateway:
            """Point the scorer at the fake judge, remembering which model was asked for."""
            chosen.append(config.name)
            return ScorerGateway(url=judge.url, model="judge", api_key="k", billing_model=config.name)

        monkeypatch.setitem(globals(), "scorer_gateway", fake_gateway)
        response = _run(
            _payload(scorer={"kind": "python", "metric_code": _JUDGE_SCORER_CODE, "model": {"name": "fake/judge"}}),
            artifact_id="job-judge",
            gepa_log_dir_path=str(tmp_path),
        )

    assert chosen == ["fake/judge"]
    chats = [request["body"]["messages"] for request in judge.requests]
    assert chats
    assert [{"role": "system", "content": "hello world"}, {"role": "user", "content": "aeiou"}] in chats
    assert all(chat[0]["role"] == "system" and chat[1] == {"role": "user", "content": "aeiou"} for chat in chats)
    assert all(r["authorization"] == "Bearer k" and r["body"]["model"] == "judge" for r in judge.requests)
    assert response.baseline_score == 0.5
    calls = len(judge.requests)
    usage = {u.model: (u.input_tokens, u.output_tokens) for u in response.usage_by_model}
    assert usage["fake/judge"] == (3 * calls, calls)
    assert usage["fake/model"] == (10 * len(fake_lm.history), 5 * len(fake_lm.history))
    assert response.total_tokens == 15 * len(fake_lm.history) + 4 * calls


def test_gateway_prefixed_reflection_usage_merges_with_the_scorer_row(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reflection LM on the managed gateway and a scorer on the same model report one usage row."""
    fake_lm.model = "litellm_proxy/fake/judge"
    with FakeGateway(reply="0.5", usage=(3, 1)) as judge:
        monkeypatch.setitem(
            globals(),
            "scorer_gateway",
            lambda config, settings: ScorerGateway(
                url=judge.url, model="judge", api_key="k", billing_model=config.name
            ),
        )
        response = _run(
            _payload(scorer={"kind": "python", "metric_code": _JUDGE_SCORER_CODE, "model": {"name": "fake/judge"}}),
            artifact_id="job-judge-merged",
            gepa_log_dir_path=str(tmp_path),
        )
    calls = len(judge.requests)
    assert response.usage_by_model == [
        ModelTokenUsage(
            model="fake/judge",
            input_tokens=10 * len(fake_lm.history) + 3 * calls,
            output_tokens=5 * len(fake_lm.history) + calls,
        )
    ]


def test_reflection_caller_hands_chat_messages_to_the_model() -> None:
    """Text prompts pass positionally, chat messages via ``messages=``, and every call is timed."""
    calls: list[tuple[Any, Any]] = []

    class LM:
        def __call__(self, prompt: Any = None, *, messages: Any = None) -> list[str]:
            """Record whether reflection uses a text prompt or chat messages.

            Args:
                prompt: Positional reflection text.
                messages: Structured reflection messages.

            Returns:
                A deterministic reflection response.
            """
            calls.append((prompt, messages))
            return ["reflected"]

    reflection_lm, durations_ms = service_mod._reflection_caller(LM())  # type: ignore[arg-type]
    assert reflection_lm("plain text") == "reflected"
    multimodal = [{"role": "user", "content": [{"type": "text", "text": "look"}]}]
    assert reflection_lm(multimodal) == "reflected"
    assert calls == [("plain text", None), (None, multimodal)]
    assert len(durations_ms) == 2
    assert all(d >= 0 for d in durations_ms)


def test_reflection_caller_returns_only_the_text_of_a_reply_with_reasoning() -> None:
    """Return the proposal text, not the dict DSPy builds when the reply also has reasoning."""

    class LM:
        def __call__(self, prompt: Any = None, *, messages: Any = None) -> list[dict[str, str]]:
            """Answer like DSPy does for a reply that carries ``reasoning_content``.

            Args:
                prompt: Positional reflection text.
                messages: Structured reflection messages.

            Returns:
                One completion with its text and reasoning.
            """
            return [{"text": "new prompt", "reasoning_content": "thinking"}]

    reflection_lm, _ = service_mod._reflection_caller(LM())  # type: ignore[arg-type]
    assert reflection_lm("plain text") == "new prompt"


def test_run_persists_every_version_it_scored(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """Record search evaluations in order and keep the baseline in its dedicated result fields.

    Args:
        fake_lm: Metered model fake used by upstream Best-of-N.
        tmp_path: Per-test artifact directory.
    """
    response = _run(_payload(), artifact_id="job-v", gepa_log_dir_path=str(tmp_path))

    assert response.versions
    assert response.seed_candidate == "hello world"
    assert response.baseline_score == pytest.approx(3 / 11)
    assert response.versions[0].candidate == "aeiou"
    assert [version.first_run for version in response.versions] == sorted(
        version.first_run for version in response.versions
    )
    assert all(version.evals >= 1 and version.score is not None for version in response.versions)
    assert response.versions[0].side_info == {"feedback": "5 vowel(s)"}
    assert max(response.versions, key=lambda version: version.score or 0.0).candidate == "aeiou"


def test_run_carries_gepa_lineage_as_a_candidate_tree(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """A GEPA run's parent lineage arrives as a tree rooted at the seed, kept out of ``details``."""
    payload = _payload(strategy={"mode": "single", "engine": BLACKBOX_ENGINE_GEPA})
    response = _run(payload, artifact_id="job-tree", gepa_log_dir_path=str(tmp_path))

    assert response.candidate_tree
    assert response.candidate_tree[0].candidate == "hello world"
    assert response.candidate_tree[0].parents == [None]
    assert all(
        parent is None or 0 <= parent < index
        for index, node in enumerate(response.candidate_tree)
        for parent in node.parents
    )
    assert any(node.candidate == response.best_candidate for node in response.candidate_tree)
    assert "candidate_tree" not in response.details


def test_version_history_sheds_images_from_the_weakest_versions_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """Over the byte cap, weak versions lose their renders but keep their text; the best keeps everything."""
    image = "data:image/png;base64," + "A" * 400

    def rendering_scorer(candidate: Any, case: Any = None) -> tuple[float, dict[str, Any]]:
        """Score by length and attach a render plus feedback.

        Args:
            candidate: The version.
            case: Ignored.

        Returns:
            The length score and side info with one image.
        """
        return float(len(candidate)), {"feedback": f"len {len(candidate)}", "render": image, "frames": [image]}

    server = service_mod.EvalServer(rendering_scorer, max_evals=10)
    for candidate in ("a", "ccc", "bb"):
        server.evaluate(candidate)
    monkeypatch.setattr(service_mod, "VERSION_SIDE_INFO_BYTE_CAP", 1_000)

    versions = service_mod._version_history(server)

    assert [version.candidate for version in versions] == ["a", "ccc", "bb"]
    weakest, best, middle = versions
    assert weakest.side_info == {"feedback": "len 1", "frames": []}
    assert middle.side_info == {"feedback": "len 2", "frames": []}
    assert best.side_info == {"feedback": "len 3", "render": image, "frames": [image]}


def test_version_history_sheds_an_unscored_versions_images_before_negative_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With negative scores, a version with no score still ranks weakest and loses its renders first (SKY-751)."""
    image = "data:image/png;base64," + "A" * 400

    def rendering_scorer(candidate: Any, case: Any = None) -> tuple[float | None, dict[str, Any]]:
        """Score by minus the length, fail the [run] entry of "ccc", and attach renders.

        Args:
            candidate: The version.
            case: Ignored.

        Returns:
            Minus the length, or no score for "ccc", and side info with two images.
        """
        info = {"feedback": f"len {len(candidate)}", "render": image, "frames": [image]}
        if candidate == "ccc":
            return None, {**info, "status": "run_failed"}
        return -float(len(candidate)), info

    server = service_mod.EvalServer(rendering_scorer, max_evals=10)
    for candidate in ("a", "ccc", "bb"):
        server.evaluate(candidate)
    monkeypatch.setattr(service_mod, "VERSION_SIDE_INFO_BYTE_CAP", 2_000)

    versions = service_mod._version_history(server)

    best, unscored, middle = versions
    assert (best.score, unscored.score, middle.score) == (-1.0, None, -2.0)
    assert "render" not in unscored.side_info
    assert unscored.side_info["frames"] == []
    assert middle.side_info["render"] == image
    assert best.side_info["render"] == image


def test_service_hands_the_progress_sink_to_the_engine_context(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job's progress sink rides into the engine context so trajectory events stream live."""
    events: list[tuple[str, dict[str, Any]]] = []
    captured: dict[str, Any] = {}

    def fake_run_strategy(strategy: Any, task: Any, server: Any, ctx: Any, cb: Any = None, *, caps: Any = None) -> Any:
        """Capture the engine context and finish immediately."""
        captured["ctx"] = ctx
        return Result(best_candidate="hello world", best_score=1.0, total_evals=0), []

    monkeypatch.setattr(service_mod, "run_strategy", fake_run_strategy)

    def sink(event: str, metrics: dict[str, Any]) -> None:
        """Record events."""
        events.append((event, metrics))

    _run(_payload(), artifact_id="job-cb", progress_callback=sink, gepa_log_dir_path=str(tmp_path))
    captured["ctx"].progress_callback("trajectory", {"score": 0.5})

    assert events[-1] == ("trajectory", {"score": 0.5})


def test_final_run_logs_a_debug_heartbeat_per_case(caplog: pytest.LogCaptureFixture) -> None:
    """Final runs log one DEBUG line per case for the verbose log view."""
    cases = [{"n": 1}, {"n": 2}]

    with caplog.at_level(logging.DEBUG, logger="core.service_gateway.optimization.blackbox.service"):
        run = service_mod._final_run(
            lambda candidate, case: (case["n"] / 4, {"feedback": f"case {case['n']}"}),
            "v",
            cases,
            label="optimized version",
            phase=PHASE_FINAL,
        )

    assert run.score == pytest.approx(0.375)
    assert run.cases == [(0.25, "case 1"), (0.5, "case 2")]
    assert run.feedback is None
    assert run.runs == 2
    heartbeats = sorted(r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG)
    assert heartbeats == [
        "optimized version final run 1/2 score=0.250",
        "optimized version final run 2/2 score=0.500",
    ]


def test_final_run_stops_scheduling_cases_once_one_fails() -> None:
    """A failing case fails the run at once and the cases still queued are never scored."""
    started: list[int] = []
    lock = threading.Lock()

    def scorer(candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
        """Fail the first case quickly; every other case takes long enough for the cancel to land."""
        with lock:
            started.append(case["n"])
        if case["n"] == 1:
            time.sleep(0.01)
            raise ValueError("boom")
        time.sleep(0.2)
        return 1.0, {}

    cases = [{"n": n} for n in range(1, 7)]
    with pytest.raises(ServiceError, match="scorer failed on the optimized version: ValueError: boom"):
        service_mod._final_run(scorer, "v", cases, label="optimized version", phase=PHASE_FINAL)

    assert set(started) <= {1, 2, 3}


def test_final_run_without_cases_scores_the_version_once() -> None:
    """Without cases the final run scores the version once and keeps its feedback and named scores."""
    seen: list[Any] = []

    def scorer(candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
        """Score once, reporting two named scores."""
        seen.append(case)
        return 0.8, {
            "feedback": "mostly right",
            "scores": {
                "accuracy": {"score": 0.9, "feedback": "one slip"},
                "tone": {"score": 0.7, "feedback": "a bit stiff"},
            },
        }

    run = service_mod._final_run(scorer, "v", [], label="starting point", phase=PHASE_BASELINE)

    assert seen == [None]
    assert (run.score, run.feedback, run.cases, run.runs) == (0.8, "mostly right", [], 1)
    assert {name: (entry.score, entry.feedback) for name, entry in run.named.items()} == {
        "accuracy": (0.9, "one slip"),
        "tone": (0.7, "a bit stiff"),
    }


def test_merged_named_score_feedback_is_cut_to_the_cap() -> None:
    """The merged feedback of a named score keeps at most the cap of characters."""
    cap = service_mod.MINIBATCH_FEEDBACK_CHAR_CAP
    side_infos = [{"scores": {"accuracy": {"score": 1.0, "feedback": "x" * cap}}} for _ in range(2)]

    merged = service_mod._mean_named_scores(side_infos)

    assert len(merged["accuracy"].feedback) == cap
    assert merged["accuracy"].feedback.startswith("Case 1: x")


def test_final_run_averages_named_scores_over_cases() -> None:
    """Each named score is the mean over the cases, and its feedback says what each case found."""

    def scorer(candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
        """Score each case with one named score."""
        return case["n"] / 2, {
            "feedback": "ok",
            "scores": {"accuracy": {"score": case["n"] / 2, "feedback": f"case {case['n']} acc"}},
        }

    run = service_mod._final_run(scorer, "v", [{"n": 1}, {"n": 2}], label="optimized version", phase=PHASE_FINAL)

    assert run.named["accuracy"].score == pytest.approx(0.75)
    assert run.named["accuracy"].feedback == "Case 1: case 1 acc\nCase 2: case 2 acc"


def test_final_run_named_feedback_skips_a_case_with_no_feedback() -> None:
    """A case whose named score has no feedback adds no empty ``Case n:`` line."""

    def scorer(candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
        """Score each case with one named score, with feedback only on the second case."""
        return 0.5, {"scores": {"accuracy": {"score": 0.5, "feedback": case["feedback"]}}}

    run = service_mod._final_run(
        scorer, "v", [{"feedback": ""}, {"feedback": "x"}], label="optimized version", phase=PHASE_FINAL
    )

    assert run.named["accuracy"].feedback == "Case 2: x"


def test_a_failed_case_counts_as_zero_in_every_named_score() -> None:
    """A case whose run failed lowers each part's mean as it lowers the total, instead of vanishing."""

    def scorer(candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
        """Fail the first case before the metric; score the second on accuracy."""
        if case["n"] == 1:
            return 0.0, {"error": "TimeoutError: the run timed out"}
        return 0.8, {"feedback": "ok", "scores": {"accuracy": {"score": 0.8, "feedback": "close"}}}

    run = service_mod._final_run(scorer, "v", [{"n": 1}, {"n": 2}], label="optimized version", phase=PHASE_FINAL)

    assert run.score == pytest.approx(0.4)
    assert run.named["accuracy"].score == pytest.approx(0.4)


@pytest.mark.parametrize(("status", "run_failed"), [(RUN_FAILED_STATUS, True), (METRIC_ERROR, False)])
def test_final_run_marks_only_a_failed_run_case(status: str, run_failed: bool) -> None:
    """The final run records a failed ``[run]`` case apart from a metric error, for the pull request rule (SKY-751).

    Args:
        status: Status the scorer gives the case with no score.
        run_failed: Whether the final run must mark a failed ``[run]`` case.
    """

    def scorer(candidate: Candidate, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Give the second case no score, with the given status.

        Args:
            candidate: The version under test.
            case: The case to score.

        Returns:
            The score and side info.
        """
        if case["n"] == 2:
            return None, {"feedback": "no score", "status": status}
        return 0.5, {"feedback": "ok"}

    run = service_mod._final_run(scorer, "v", [{"n": 1}, {"n": 2}], label="starting point", phase=PHASE_BASELINE)

    assert (run.score, run.run_failed) == (None, run_failed)


def test_final_run_keeps_each_cases_observation_for_both_versions() -> None:
    """A scorer that measures its runs gives each case result the baseline's and the winner's observation."""

    class ObservedScorer:
        """Scores every case 1.0 and reports a time that depends on the version."""

        def __call__(self, candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
            """Score without an observation (the optimizer's path)."""
            return 1.0, {"feedback": "ok"}

        def score_observed(self, candidate: Candidate, case: Any) -> tuple[float, dict[str, Any], dict[str, Any]]:
            """Score and report this run's time."""
            return 1.0, {"feedback": "ok"}, {"timing": {"task_ms": 100.0 if candidate == "slow" else 10.0}}

    scorer = ObservedScorer()
    cases = [{"n": 1}, {"n": 2}]
    baseline = service_mod._final_run(scorer, "slow", cases, label="starting point", phase=PHASE_BASELINE)
    best = service_mod._final_run(scorer, "fast", cases, label="optimized version", phase=PHASE_FINAL)
    rows = service_mod._case_results(baseline, best)

    assert [row.baseline_observation["timing"]["task_ms"] for row in rows if row.baseline_observation] == [100.0] * 2
    assert [row.best_observation["timing"]["task_ms"] for row in rows if row.best_observation] == [10.0] * 2


def test_final_run_without_observations_leaves_them_empty() -> None:
    """A plain scorer function gives case results with no observation, as before."""
    run = service_mod._final_run(
        lambda c, case: (0.5, {"feedback": "f"}), "v", [{"n": 1}], label="x", phase=PHASE_FINAL
    )

    assert run.observations == [None]
    assert service_mod._case_results(run, run)[0].best_observation is None


def test_version_history_shows_the_validation_score_and_keeps_the_running_mean() -> None:
    """A version the engine scored on the validation set shows that score; the running mean rides along."""
    server = EvalServer(vowel_scorer, max_evals=4)
    server.evaluate("aaa")
    server.evaluate("aaa")
    server.evaluate("bcd")

    versions = service_mod._version_history(server, {"aaa": 0.75})

    assert [(v.candidate, v.score, v.mean_score, v.evals) for v in versions] == [
        ("aaa", 0.75, server.mean_score("aaa"), 2),
        ("bcd", server.mean_score("bcd"), server.mean_score("bcd"), 1),
    ]


def test_version_history_shows_the_run_failure_text_and_its_status() -> None:
    """A version whose [run] entry failed shows that failure as its error, apart from a metric crash (SKY-751)."""
    failure = "Run failed: ConnectionError: egress blocked"

    def scorer(candidate: Candidate, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Fail the run of ``broken``, crash the metric on ``crash`` and score the rest.

        Args:
            candidate: The version.
            case: The case (unused).

        Returns:
            No score with the failure's status, or a score of 0.5.
        """
        if candidate == "broken":
            return None, {"feedback": failure, "status": RUN_FAILED_STATUS}
        if candidate == "crash":
            raise ValueError("cannot score this")
        return 0.5, {"feedback": "ok"}

    server = EvalServer(scorer, max_evals=5)
    for candidate in ("broken", "crash", "fine"):
        server.evaluate(candidate)

    versions = {version.candidate: version for version in service_mod._version_history(server)}

    assert (versions["broken"].score, versions["broken"].side_info["status"]) == (None, RUN_FAILED_STATUS)
    assert versions["broken"].side_info["error"] == failure
    assert (versions["crash"].score, versions["crash"].side_info["status"]) == (None, METRIC_ERROR)
    assert "cannot score this" in versions["crash"].side_info["error"]
    assert versions["fine"].score == 0.5


def test_validation_scores_come_from_every_lane_with_the_later_lane_winning() -> None:
    """Lineage from every lane feeds the map; a candidate seen again takes the later lane's score."""
    explore = LaneOutcome(
        engine="gepa",
        phase="explore",
        status="completed",
        metadata={
            "candidate_tree": [
                {"candidate": "seed", "val_score": 0.2},
                {"candidate": {"system": "x"}, "val_score": 0.5},
                {"candidate": "never swept", "val_score": None},
            ]
        },
    )
    bare = LaneOutcome(engine="best_of_n", phase="explore", status="completed")
    continued = LaneOutcome(
        engine="gepa",
        phase="continue",
        status="completed",
        metadata={"candidate_tree": [{"candidate": "seed", "val_score": 0.4}]},
    )

    assert service_mod._validation_scores([explore, bare, continued]) == {
        "seed": 0.4,
        candidate_key({"system": "x"}): 0.5,
    }


def test_run_versions_show_the_tree_score_as_their_headline(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """Every version the candidate tree knows shows the tree's validation score, with its running mean alongside."""
    payload = _payload(strategy={"mode": "single", "engine": BLACKBOX_ENGINE_GEPA})
    response = _run(payload, artifact_id="job-headline", gepa_log_dir_path=str(tmp_path))

    by_candidate = {version.candidate: version for version in response.versions}
    swept = [node for node in response.candidate_tree if node.val_score is not None]
    assert swept
    for node in swept:
        version = by_candidate[node.candidate]
        assert version.score == node.val_score
        assert version.mean_score is not None
        assert version.evals >= 1


def test_final_run_rescores_both_versions_outside_the_budget(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The winner is picked from the run's scores, then both versions are scored afresh on validation and test.

    Args:
        fake_lm: Metered model fake used by upstream Best-of-N.
        tmp_path: Per-test artifact directory.
        monkeypatch: Pytest fixture wrapping the job's scorer.
    """
    real_build = _build_scorer
    recorders: list[_RecordingScorer] = []

    def build(*args: Any, **kwargs: Any) -> _RecordingScorer:
        """Wrap the real sandboxed scorer so every call is recorded."""
        recorders.append(_RecordingScorer(real_build(*args, **kwargs)))
        return recorders[-1]

    monkeypatch.setitem(globals(), "_build_scorer", build)

    response = _run(_payload(), artifact_id="job-final", gepa_log_dir_path=str(tmp_path))

    calls = recorders[0].calls
    splits = service_mod.legacy_case_splits(list(_CASES), 1)
    held_out = len(splits.val) + len(splits.test)
    assert response.total_scorer_runs <= 28
    assert response.final_scorer_runs == 2 * held_out
    assert len(calls) == response.total_scorer_runs + response.final_scorer_runs
    test_ids = {case["i"] for case in splits.test}
    search_calls = calls[: response.total_scorer_runs]
    assert all(case is None or case["i"] not in test_ids for _, case in search_calls)
    final_calls = calls[-response.final_scorer_runs :]
    assert sorted(candidate for candidate, _ in final_calls) == ["aeiou"] * held_out + ["hello world"] * held_out
    assert response.baseline_score == pytest.approx(3 / 11)
    assert response.best_score == 1.0
    assert response.case_count == len(splits.test)
    assert [(row.baseline_score, row.best_score) for row in response.case_results] == [
        (pytest.approx(3 / 11), 1.0)
    ] * len(splits.test)
    assert response.case_results[0].best_feedback == "5 vowel(s)"


def test_one_case_run_scores_and_reports_that_case(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """A single case is enough: no split can leave an engine or the final run empty-handed.

    Args:
        fake_lm: Metered model fake used by upstream Best-of-N.
        tmp_path: Per-test artifact directory.
    """
    response = _run(
        _payload(cases=_CASES[:1], budget={"max_scorer_runs": 4}),
        artifact_id="job-one-case",
        gepa_log_dir_path=str(tmp_path),
    )

    assert response.case_count == 1
    assert response.final_scorer_runs == 2
    assert response.baseline_score == pytest.approx(3 / 11)
    assert response.best_score == 1.0
    assert len(response.case_results) == 1


@pytest.mark.parametrize("evaluated", [False, True])
def test_budget_stop_preserves_only_evaluated_incumbent_and_skips_final_test(fake_lm, tmp_path, monkeypatch, evaluated):
    """Keep a completed selection without starting a final paid holdout pass.

    Args:
        fake_lm: Deterministic reflection model.
        tmp_path: Private optimizer workspace.
        monkeypatch: Dependency replacement fixture.
        evaluated: Whether upstream has published a completed aggregate selection.
    """
    final_runs = []

    def final_run(*args, **kwargs):
        """Record which final runs were actually requested."""
        final_runs.append(kwargs["phase"])

    def strategy(*args, **kwargs):
        """Stop after the upstream incumbent publication boundary."""
        stop = BudgetReached()
        if evaluated:
            stop.result = Result(
                best_candidate="tested candidate",
                best_score=0.7,
                total_evals=3,
                metadata={"selection_source": "upstream_fixture"},
            )
            stop.evidence["selection_scope"] = "validation"
        raise stop

    monkeypatch.setattr(service_mod, "_final_run", final_run)
    monkeypatch.setattr(service_mod, "run_strategy", strategy)
    with pytest.raises(BudgetReached) as caught:
        _run(_payload(), artifact_id="budget-fixture", gepa_log_dir_path=str(tmp_path))
    assert final_runs == []
    if evaluated:
        response = caught.value.result
        assert response.best_candidate == "tested candidate"
        assert response.best_score is None
        assert response.details["optimizer_best_score"] == 0.7
        assert response.details["failed_cases"] is None
        assert caught.value.evidence["candidate_origin"] == "optimized"
    else:
        response = caught.value.result
        assert response.best_candidate == "hello world"
        assert response.baseline_score is None
        assert response.best_score is None
        assert caught.value.evidence["candidate_origin"] == "seed"
    assert caught.value.evidence["final_evaluation_completed"] is False


def test_budget_stop_during_the_final_run_keeps_the_winner_unscored(fake_lm, tmp_path, monkeypatch):
    """A budget stop in the final run still reports the winner, without final scores.

    Args:
        fake_lm: Deterministic reflection model.
        tmp_path: Private optimizer workspace.
        monkeypatch: Dependency replacement fixture.
    """

    def final_run(*_args, **_kwargs):
        """Stop before returning any final score."""
        raise BudgetReached()

    monkeypatch.setattr(service_mod, "_final_run", final_run)
    with pytest.raises(BudgetReached) as caught:
        _run(_payload(), artifact_id="budget-fixture", gepa_log_dir_path=str(tmp_path))

    assert caught.value.result.best_candidate == "aeiou"
    assert caught.value.result.baseline_score is None
    assert caught.value.result.best_score is None


@pytest.mark.parametrize(
    "strategy",
    [{"mode": "auto"}, {"mode": "single", "engine": "autoresearch"}],
)
def test_budget_backed_native_run_leaves_its_cost_ceiling_to_the_ledger(
    monkeypatch: pytest.MonkeyPatch, strategy: dict[str, str]
) -> None:
    """Demand a cost ceiling only from a native run that no execution budget backs.

    Args:
        monkeypatch: Pytest fixture for deterministic runtime capabilities.
        strategy: Upstream recipe being validated.
    """
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    validate_blackbox_payload(
        _payload(strategy=strategy, execution_budget_id="budget-1", max_cost_cents=None), verify_scorer=False
    )
    with pytest.raises(ServiceError, match="Set a total spending budget"):
        validate_blackbox_payload(_payload(strategy=strategy, max_cost_cents=None), verify_scorer=False)


def test_new_requests_naming_claude_code_are_rejected() -> None:
    """Refuse a new Claude Code proposer outside the Mac app (SKY-1218)."""
    # ``_payload`` loads a stored payload, which skips the Mac app check (SKY-1218).
    with pytest.raises(ValueError, match="runs only in the Mac app"):
        BlackboxProposer.model_validate({"harness": "claude_code"})


def test_proposer_accepts_any_offered_harness_and_rejects_unlaunchable_ones() -> None:
    """Let the request pick the proposer harness and engine knobs while refusing shapes the sandbox cannot run."""
    request = _payload(proposer={"harness": "pi", "max_candidates_per_iter": 2, "ralph": False})
    assert request.proposer.harness == "pi"
    assert request.proposer.max_candidates_per_iter == 2
    assert request.proposer.ralph is False
    assert _payload().proposer.harness == "pi"
    custom = _payload(proposer={"harness": "custom", "run_command": "my-agent {prompt_file}"})
    assert custom.proposer.run_command == "my-agent {prompt_file}"
    with pytest.raises(ValueError, match="harness"):
        _payload(proposer={"harness": "no_such_harness"})
    with pytest.raises(ValueError, match="run_command"):
        _payload(proposer={"harness": "custom"})


def test_shinka_duplicate_rejection_names_its_embeddings_route() -> None:
    """Pass the scoped embeddings route only when duplicate rejection is on."""
    gateway = GatewayConfig(url="https://gw.example/v1", api_key="run-key")
    single = {"mode": "single", "engine": "shinka_evolve"}
    route = {
        "url": "https://relay/v1",
        "token": "chat",
        "model": "m",
        "embedding": {"url": "https://relay/v1", "token": "emb", "model": "openai/e"},
    }
    scoped = _payload(
        strategy=single,
        shinka={"novelty": True},
        reflection_model_config={"name": "fake/model", "extra": {"_skynet_budget_route": route}},
    )

    assert service_mod._shinka_embedding(_payload(strategy=single), gateway) is None
    assert service_mod._shinka_embedding(scoped, gateway) == {
        "model": "openai/e",
        "url": "https://relay/v1",
        "token": "emb",
    }
    unscoped = service_mod._shinka_embedding(_payload(strategy=single, shinka={"novelty": True}), gateway)
    assert unscoped == {"model": "openai/text-embedding-3-small", "url": "https://gw.example/v1", "token": "run-key"}


def test_engine_catalog_for_a_repository_offers_every_engine_and_auto() -> None:
    """A repository run can pick Auto or any single engine the deployment offers, ShinkaEvolve included."""
    catalog = service_mod.engine_catalog()

    available = {entry.id for entry in catalog.engines if entry.available}
    assert catalog.target_kind == "repo"
    assert "shinka_evolve" in {entry.id for entry in catalog.engines}
    assert "gepa" in available
    assert all(entry.unavailable_reason for entry in catalog.engines if not entry.available)


_DEEP_NEGATIVE_CODE = """
def score(candidate, case=None):
    if candidate == "broken":
        raise RuntimeError("syntax error in the version")
    if candidate == "legal-better":
        return {"score": -2e9, "feedback": "legal improvement"}
    return {"score": -3e9, "feedback": "legal"}
"""


def test_a_crashed_version_is_never_chosen_even_when_every_valid_score_is_deeply_negative(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deeply negative valid scores never let a metric_error version win, show a number or log one."""

    def search(
        strategy: object, task: object, server: EvalServer, ctx: Any, cb: object = None, *, caps: object = None
    ) -> tuple[Result, list[LaneOutcome]]:
        """Score a valid version and a crashing one; return the crashed one, as a confused engine would."""
        server.evaluate("legal-better")
        broken_score, broken_side_info = server.evaluate("broken")
        assert broken_score is None
        assert broken_side_info["status"] == METRIC_ERROR
        ctx.progress_callback(PROGRESS_OPTIMIZER, {"score": UNSCORED, "candidate": "broken"})
        lane = LaneOutcome(
            engine=BLACKBOX_ENGINE_BEST_OF_N,
            phase="explore",
            status="completed",
            best_score=UNSCORED,
            best_candidate="broken",
        )
        result = Result(
            best_candidate="broken",
            best_score=UNSCORED,
            total_evals=server.used,
            metadata={"candidate_tree": [{"candidate": "broken", "parents": [], "val_score": UNSCORED}]},
        )
        return result, [lane]

    monkeypatch.setattr(service_mod, "run_strategy", search)
    events: list[tuple[str, dict[str, Any]]] = []

    response = _run(
        _payload(scorer={"kind": "python", "metric_code": _DEEP_NEGATIVE_CODE}),
        artifact_id="job-floor",
        progress_callback=lambda event, metrics: events.append((event, metrics)),
        gepa_log_dir_path=str(tmp_path),
    )

    assert response.best_candidate == "legal-better"
    assert response.best_score == pytest.approx(-2e9)
    broken = next(version for version in response.versions if version.candidate == "broken")
    assert broken.score is None
    assert broken.mean_score is None
    assert broken.side_info["status"] == METRIC_ERROR
    assert "RuntimeError: syntax error in the version" in broken.side_info["error"]
    assert response.lanes[0].best_score is None
    assert response.candidate_tree[0].val_score is None
    assert response.details["optimizer_best_score"] is None
    assert (PROGRESS_OPTIMIZER, {"score": None, "candidate": "broken"}) in events
    assert UNSCORED not in [value for _, metrics in events for value in metrics.values()]


def _crash_metric_on(monkeypatch: pytest.MonkeyPatch, crashing: set[str]) -> None:
    """Make the metric crash on ``crashing`` and make the search return "winner".

    Args:
        monkeypatch: The test's monkeypatch fixture.
        crashing: The versions the metric crashes on.
    """
    real_build_scorer = _build_scorer

    def build_scorer(*args: Any, **kwargs: Any) -> Any:
        """Wrap the real scorer so the metric crashes on the winner."""
        inner = real_build_scorer(*args, **kwargs)

        class Crashing:
            """Report a metric error on the winner, like the workspace scorer does."""

            usage = inner.usage

            def __call__(self, candidate: Candidate, case: Any = None) -> tuple[float | None, dict[str, Any]]:
                """Return a metric error for the winner, else the real score.

                Args:
                    candidate: The version to score.
                    case: The case, if any.

                Returns:
                    The score and side info.
                """
                if candidate in crashing:
                    return None, {"error": "KeyError: 'answer'", "status": METRIC_ERROR}
                return inner(candidate, case)

            def close(self) -> None:
                """Close the wrapped scorer."""
                inner.close()

        return Crashing()

    monkeypatch.setitem(globals(), "_build_scorer", build_scorer)
    monkeypatch.setattr(
        service_mod,
        "run_strategy",
        lambda strategy, task, server, ctx, cb=None, *, caps=None: (
            Result(best_candidate="winner", best_score=1.0, total_evals=0),
            [],
        ),
    )


def test_a_metric_error_in_the_final_run_has_no_score_and_keeps_the_seed(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A winner the metric crashes on in the final run gets no score, never 0, and the seed stays."""
    _crash_metric_on(monkeypatch, {"winner"})

    with caplog.at_level(logging.WARNING, logger="core.service_gateway.optimization.blackbox.service"):
        response = _run(_payload(), artifact_id="job-final-crash", gepa_log_dir_path=str(tmp_path))

    assert any(
        "optimized version has no score: metric_error" in record.getMessage()
        and "KeyError: 'answer'" in record.getMessage()
        for record in caplog.records
    )
    assert response.regression_guard_applied is True
    assert response.best_candidate == "hello world"
    assert response.best_score == response.baseline_score
    assert response.best_score is not None


def test_a_run_fails_when_the_metric_crashes_on_the_winner_and_the_seed(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kept seed has no valid case either, so the run fails with the cause (SKY-221)."""
    _crash_metric_on(monkeypatch, {"winner", "hello world"})

    with pytest.raises(ServiceError, match=r"starting point failed on every case .*KeyError: 'answer'"):
        _run(_payload(), artifact_id="job-final-crash", gepa_log_dir_path=str(tmp_path))


_RUN_FAILS_CODE = """
def score(candidate, case=None):
    if candidate in FAILING and (case is None or case["i"] % FAILED_EVERY == 0):
        return {
            "score": 0.0,
            "feedback": "Run failed: Traceback (most recent call last):\\nConnectionError: egress blocked",
        }
    return {"score": VALID_SCORE, "feedback": "ok"}
"""

# Enough cases that every split, fixed by the seed, has odd and even cases.
_MANY_CASES = [{"target": "aeiou", "i": i} for i in range(40)]


def _run_fails_code(failing: set[str], every: int = 1, valid_score: float = 0.5) -> str:
    """Build a scorer whose run entry crashes for some versions on some cases.

    Args:
        failing: The versions whose run crashes.
        every: The run crashes on cases whose index is a multiple of this.
        valid_score: The score of every run that does not crash.

    Returns:
        The scorer code.
    """
    return (
        _RUN_FAILS_CODE.replace("FAILING", repr(sorted(failing)))
        .replace("FAILED_EVERY", str(every))
        .replace("VALID_SCORE", repr(valid_score))
    )


def _winner_strategy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make the search return "winner" without scoring anything.

    Args:
        monkeypatch: The test's monkeypatch fixture.

    Returns:
        A list that gets one entry each time the search starts.
    """
    calls: list[str] = []

    def search(
        strategy: object, task: object, server: object, ctx: object, cb: object = None, *, caps: object = None
    ) -> tuple[Result, list[LaneOutcome]]:
        """Record the call and return the winner."""
        calls.append("search")
        return Result(best_candidate="winner", best_score=1.0, total_evals=0), []

    monkeypatch.setattr(service_mod, "run_strategy", search)
    return calls


def _failure_counts(caplog: pytest.LogCaptureFixture, label: str) -> list[tuple[int, int]]:
    """Return the (failed, runs) pairs that the run logged for ``label``.

    Args:
        caplog: The test's log capture.
        label: The version label, for example "starting point".

    Returns:
        One pair for each logged partial failure.
    """
    return [
        (int(match[1]), int(match[2]))
        for record in caplog.records
        if (match := re.search(rf"^{label} failed on (\d+) of (\d+) run\(s\)", record.getMessage()))
    ]


class _AsRepositoryScorer:
    """Give a python scorer's "Run failed:" case no score and the ``run_failed`` status, as the repository scorer does.

    A metric may not set ``status`` itself (SKY-769), so the stand-in adds it (SKY-751).
    """

    def __init__(self, scorer: Any) -> None:
        """Wrap ``scorer``.

        Args:
            scorer: The python scorer that stands in for the repository scorer.
        """
        self._scorer = scorer

    def __getattr__(self, name: str) -> Any:
        """Return the wrapped scorer's attribute, for example ``usage`` or ``close``.

        Args:
            name: Attribute name.

        Returns:
            The wrapped scorer's attribute of that name.
        """
        return getattr(self._scorer, name)

    def __call__(self, candidate: Candidate, case: Any = None) -> tuple[float | None, dict[str, Any]]:
        """Score one case; a case whose feedback starts with "Run failed:" loses its score.

        Args:
            candidate: The version to score.
            case: The case to score it on.

        Returns:
            The score, or None for a failed run, and the side info.
        """
        score, side_info = self._scorer(candidate, case)
        if str(side_info.get("feedback", "")).startswith("Run failed:"):
            return None, {**side_info, "status": "run_failed"}
        return score, side_info


@_with_gateway
def _run_as_repository(payload: BlackboxRunRequest, tmp_path: Path, artifact_id: str) -> BlackboxRunResponse:
    """Run ``payload`` with its python scorer in the place of the repository scorer.

    A real repository run needs a repository box and a native proposer. Here
    the python scorer stands in for the repository scorer's reply, so the run
    honors its ``run_failed`` status the way it honors the repository scorer's.
    The run has the test gateway, as :func:`_run` does.

    Args:
        payload: The job; its python scorer returns what the repository scorer would.
        tmp_path: Private optimizer workspace.
        artifact_id: Job id.

    Returns:
        The run's response.
    """
    return service_mod.run_job(
        service_mod.job_spec_from_payload(payload),
        _AsRepositoryScorer(_build_scorer(payload.scorer, job_id=artifact_id)),
        service_mod.legacy_case_splits(list(payload.cases or []), payload.seed),
        artifact_id=artifact_id,
        started=time.perf_counter(),
        progress_callback=None,
        gepa_log_dir_path=str(tmp_path),
    )


def test_a_repository_run_where_every_case_fails_ends_as_failed(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run entry that crashes on every case fails the run after the search, with the cause (SKY-221).

    The search still runs: it could fix a starting point that crashes.
    """
    calls = _winner_strategy(monkeypatch)

    with pytest.raises(ServiceError, match=r"failed on every case .*ConnectionError: egress blocked"):
        _run_as_repository(
            _payload(scorer={"kind": "python", "metric_code": _run_fails_code({"hello world", "winner"})}),
            tmp_path,
            "job-all-fail",
        )

    assert calls == ["search"]


def test_a_repository_run_where_some_cases_fail_succeeds_and_reports_the_count(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Some failed cases keep the run but leave no score; the run keeps the start and says why (SKY-221, SKY-751).

    Args:
        fake_lm: Reflection model stand-in.
        tmp_path: Folder for the repository run.
        monkeypatch: Sets the winner strategy.
        caplog: Captures the service warnings.
    """
    calls = _winner_strategy(monkeypatch)
    code = _run_fails_code({"hello world", "winner"}, every=2)

    with caplog.at_level(logging.WARNING, logger="core.service_gateway.optimization.blackbox.service"):
        response = _run_as_repository(
            _payload(scorer={"kind": "python", "metric_code": code}, cases=_MANY_CASES), tmp_path, "job-some-fail"
        )

    report_on = service_mod.report_cases(service_mod.legacy_case_splits(list(_MANY_CASES), 1))
    failed = sum(1 for case in report_on if case["i"] % 2 == 0)
    assert calls == ["search"]
    assert response.best_candidate == "hello world"
    assert response.regression_guard_applied is True
    assert response.best_score is None
    assert response.baseline_score is None
    assert response.metric_improvement is None
    assert 0 < failed < len(report_on)
    assert response.details["failed_cases"] == failed
    assert _failure_counts(caplog, "starting point") == [(failed, len(report_on))]
    assert any("No version has a score" in record.getMessage() for record in caplog.records)


def test_a_scored_version_beats_a_starting_point_that_fails_some_cases(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fully scored version beats a starting point with a failed case; no start score, no improvement (SKY-751).

    Args:
        fake_lm: Reflection model stand-in.
        tmp_path: Folder for the repository run.
        monkeypatch: Sets the winner strategy.
    """
    calls = _winner_strategy(monkeypatch)
    code = _run_fails_code({"hello world"}, every=2)

    response = _run_as_repository(
        _payload(scorer={"kind": "python", "metric_code": code}, cases=_MANY_CASES), tmp_path, "job-start-fails"
    )

    assert calls == ["search"]
    assert response.best_candidate == "winner"
    assert response.regression_guard_applied is False
    assert response.best_score == 0.5
    assert response.baseline_score is None
    assert response.metric_improvement is None
    assert response.details["failed_cases"] == 0
    assert response.details["baseline_run_failed"] is True


def test_a_metric_error_on_the_starting_point_never_marks_a_failed_run(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A metric error leaves the starting point unscored, but its final run has no failed ``[run]`` case (SKY-751).

    Args:
        fake_lm: Reflection model stand-in.
        tmp_path: Folder for the run.
        monkeypatch: Makes the metric crash on the starting point.
    """
    _crash_metric_on(monkeypatch, {"hello world"})

    response = _run(_payload(), artifact_id="job-start-crash", gepa_log_dir_path=str(tmp_path))

    assert response.baseline_score is None
    assert response.details["baseline_run_failed"] is False


def test_a_budget_stop_in_the_winners_held_out_run_marks_no_finished_final_run(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The starting point's held-out run finished, the winner's did not, so no run-failed flag is set (SKY-751).

    Args:
        fake_lm: Reflection model stand-in.
        tmp_path: Folder for the run.
        monkeypatch: Stops the budget in the winner's held-out run.
    """
    real_final_run = service_mod._final_run

    def final_run(*args: Any, **kwargs: Any) -> service_mod.FinalRun:
        """Stop the budget in the winner's held-out run; run every other final run.

        Args:
            *args: The final run's positional arguments.
            **kwargs: The final run's keyword arguments.

        Returns:
            The real final run.
        """
        if kwargs["label"] == "optimized version on held-out cases":
            raise BudgetReached()
        return real_final_run(*args, **kwargs)

    _winner_strategy(monkeypatch)
    monkeypatch.setattr(service_mod, "_final_run", final_run)
    with pytest.raises(BudgetReached) as caught:
        _run(_payload(), artifact_id="job-held-out-stop", gepa_log_dir_path=str(tmp_path))

    response = caught.value.result
    assert response.baseline_score is not None
    assert response.best_score is None
    assert response.details["baseline_run_failed"] is None


def test_a_repository_run_keeps_the_contract_source_out_of_its_metadata(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored result holds no guest-side contract source; the stored payload holds the true one (SKY-693)."""
    _winner_strategy(monkeypatch)
    # The stubbed search never calls the proposer, so the test gateway gets no call.
    monkeypatch.setattr(service_mod, "gateway_from_settings", lambda settings: _TEST_GATEWAY)
    payload = _payload(scorer={"kind": "python", "metric_code": _run_fails_code(set(), valid_score=0.0)})
    # The parent strips the drafts before the guest gets them, so the guest's
    # validator sees no ascent.toml and resets the source to "repository".
    repo = BlackboxRepoSource(repository="o/r", editable_paths=["src"])
    assert repo.contract_source == "repository"
    target = BlackboxTarget(kind="repo", repo=repo)
    job = replace(service_mod.job_spec_from_payload(payload), target=target)

    response = service_mod.run_job(
        job,
        _build_scorer(payload.scorer, job_id="job-source"),
        service_mod.legacy_case_splits(list(payload.cases or []), payload.seed),
        artifact_id="job-source",
        started=time.perf_counter(),
        progress_callback=None,
        gepa_log_dir_path=str(tmp_path),
    )

    repo_meta = response.optimization_metadata["target"]["repo"]
    assert repo_meta["repository"] == "o/r"
    assert "contract_source" not in repo_meta


class _NativeOptionsBuiltError(Exception):
    """Stop a run once the service builds its native options."""


def test_a_repository_run_hands_the_files_proposer_and_its_setup_to_the_native_engines(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_native_proposers: list[tuple[str, EngineContext]],
) -> None:
    """The snapshot's proposer fields reach ``NativeOptions.repo`` (SKY-753, SKY-830).

    Args:
        fake_lm: Fake reflection model for the run.
        tmp_path: Log folder for the run.
        monkeypatch: The options capture.
        fake_native_proposers: Fake native proposers, so no engine starts.
    """
    built: list[dict[str, Any]] = []

    def capture(**options: Any) -> NativeOptions:
        """Keep the native options and stop the run.

        Args:
            **options: The options the service builds.

        Raises:
            _NativeOptionsBuiltError: Always, after it keeps the options.
        """
        built.append(options)
        raise _NativeOptionsBuiltError

    monkeypatch.setattr(service_mod, "NativeOptions", capture)
    payload = _payload(max_cost_cents=100)
    job = replace(
        service_mod.job_spec_from_payload(payload),
        target=BlackboxTarget(kind="repo", repo=BlackboxRepoSource(repository="o/r", editable_paths=["src"])),
    )
    setup = ["npm", "ci"]
    servers = [{"name": "web", "url": "https://web.example.com/mcp"}]

    with pytest.raises(_NativeOptionsBuiltError):
        service_mod.run_job(
            job,
            _build_scorer(payload.scorer, job_id="job-file-proposer"),
            service_mod.legacy_case_splits(list(payload.cases or []), payload.seed),
            artifact_id="job-file-proposer",
            started=time.perf_counter(),
            progress_callback=None,
            gepa_log_dir_path=str(tmp_path),
            repo_snapshot={"chunks": [], "file_proposer": True, "proposer_setup": setup, "proposer_mcp": servers},
        )

    assert built[0]["repo"]["file_proposer"] is True
    assert built[0]["repo"]["proposer_setup"] == setup
    assert built[0]["repo"]["proposer_mcp"] == servers


def test_a_shinka_evolve_repository_run_without_a_proposer_entry_starts(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service keeps the snapshot's own flag, so ShinkaEvolve passes its [proposer] entry check (SKY-1090).

    The engine stops at its empty evaluation budget, the first check after the proposer checks.

    Args:
        fake_lm: Fake reflection model for the run.
        tmp_path: Log folder for the run.
        monkeypatch: The options capture.
    """
    built: list[dict[str, Any]] = []

    def capture(**options: Any) -> NativeOptions:
        """Keep the native options and stop the run.

        Args:
            **options: The options the service builds.

        Raises:
            _NativeOptionsBuiltError: Always, after it keeps the options.
        """
        built.append(options)
        raise _NativeOptionsBuiltError

    monkeypatch.setattr(service_mod, "NativeOptions", capture)
    monkeypatch.setattr(service_mod, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    monkeypatch.setattr(service_mod, "gateway_from_settings", lambda _settings: _TEST_GATEWAY)
    payload = _payload(strategy={"mode": "single", "engine": "shinka_evolve"}, max_cost_cents=100)
    job = replace(
        service_mod.job_spec_from_payload(payload),
        target=BlackboxTarget(kind="repo", repo=BlackboxRepoSource(repository="o/r", editable_paths=["src"])),
    )
    with pytest.raises(_NativeOptionsBuiltError):
        service_mod.run_job(
            job,
            _build_scorer(payload.scorer, job_id="job-shinka-repo"),
            service_mod.legacy_case_splits(list(payload.cases or []), payload.seed),
            artifact_id="job-shinka-repo",
            started=time.perf_counter(),
            progress_callback=None,
            gepa_log_dir_path=str(tmp_path),
            repo_snapshot={"chunks": []},
        )
    options = NativeOptions(**built[0])
    assert options.repo is not None
    assert options.repo["file_proposer"] is False
    ctx: Any = SimpleNamespace(
        call_model=lambda *args, **kwargs: None, native_options=options, repo_seed=RepoSeed(tree_id="seed")
    )
    engine = shinka_evolve_mod.ShinkaEvolveEngine(python=sys.executable)
    empty: Any = SimpleNamespace(remaining=0)

    with pytest.raises(BudgetExhaustedError):
        engine.run(Task(seed_candidate="seed"), empty, ctx)


def test_a_run_where_every_case_scores_a_valid_zero_succeeds(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A valid 0.0 on every case is a score, not a failure, so the run succeeds (SKY-221)."""
    calls = _winner_strategy(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="core.service_gateway.optimization.blackbox.service"):
        response = _run_as_repository(
            _payload(scorer={"kind": "python", "metric_code": _run_fails_code(set(), valid_score=0.0)}),
            tmp_path,
            "job-zero",
        )

    assert calls == ["search"]
    assert response.baseline_score == 0.0
    assert response.best_score == 0.0
    assert response.details["failed_cases"] == 0
    assert _failure_counts(caplog, "optimized version") == []


def test_a_repository_run_keeps_the_starting_point_when_the_winner_fails_on_every_case(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regression guard keeps a valid starting point over a winner whose run crashes on every case (SKY-221).

    The seed scores a valid 0.0, as high as the crashed winner, so only the
    failure count makes the guard keep the seed and the run succeeds.
    """
    calls = _winner_strategy(monkeypatch)
    code = _run_fails_code({"winner"}, valid_score=0.0)

    response = _run_as_repository(_payload(scorer={"kind": "python", "metric_code": code}), tmp_path, "job-winner-fail")

    assert calls == ["search"]
    assert response.regression_guard_applied is True
    assert response.best_candidate == "hello world"
    assert response.best_score == 0.0
    assert response.details["failed_cases"] == 0


def test_a_user_scorer_status_never_fails_a_run(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user's own scorer with "Run failed:" feedback keeps its valid scores (SKY-221).

    Only the repository scorer sets the ``run_failed`` status. A metric's own
    ``status`` key is an error (SKY-769), so a user cannot fail the run.
    """
    calls = _winner_strategy(monkeypatch)

    response = _run(
        _payload(scorer={"kind": "python", "metric_code": _run_fails_code({"hello world", "winner"})}),
        artifact_id="job-user-status",
        gepa_log_dir_path=str(tmp_path),
    )

    assert calls == ["search"]
    assert response.baseline_score == 0.0
    assert response.best_score == 0.0
    assert response.details["failed_cases"] == 0


def test_a_repository_metric_status_never_marks_a_failed_run(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A metric's own ``status: run_failed`` is an unknown key, so it never marks a failed run (SKY-221, SKY-769).

    Args:
        tmp_path: Scratch folder.
        caplog: The test's log capture.
    """
    code = "def score(repo_path, case=None):\n    return {'score': 0.5, 'feedback': 'ok', 'status': 'run_failed'}\n"
    scorer = _probed(tmp_path, None, code=code)
    try:
        scorer.prepare()
        reply = scorer.dispatch({"candidate": "", "case": {"input": 1}})
    finally:
        scorer.close()

    assert reply.status == 422
    assert "run_failed" not in reply.body.decode()
    assert "unknown key `status`" in caplog.text


class _PendingNote:
    """Stand in for the rule judge with one note the agent has not read yet."""

    def take_notes(self) -> list[str]:
        """Return the pending note.

        Returns:
            One rule warning.
        """
        return ["Rule warning: do not edit the tests."]


def test_a_run_fails_when_every_repository_run_fails_behind_a_rule_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rule-judge note before "Run failed" feedback does not hide the failure (SKY-221 review F3).

    The repository scorer answers through ``RepoScorer.dispatch``, and the job
    reads that answer through the relay and ``normalize_score``. A local box
    refuses root, so the [run] supervisor runs as the test's user here; the
    Docker tests prove the root supervisor (SKY-398).
    """
    run = LocalSubprocessSession.run

    def without_root(self: LocalSubprocessSession, command: str, *, sudo: bool = False, **options: Any) -> Any:
        """Run the command as the test's user; ``sudo`` is ignored."""
        return run(self, command, **options)

    monkeypatch.setattr(LocalSubprocessSession, "run", without_root)
    scorer = _probed(tmp_path, "src/cand.py:boom")
    scorer._rule_judge = _PendingNote()

    def relayed(candidate: Candidate, case: Any = None) -> tuple[float, dict[str, Any]]:
        """Score one case the way ``RemoteScorer`` reads the repository scorer's reply."""
        return scorer_mod.normalize_score(
            json.loads(scorer.dispatch({"candidate": candidate, "case": case}).body), own_keys=True
        )

    try:
        scorer.prepare()
        run = service_mod._final_run(
            relayed,
            "",
            [{"input": 1}, {"input": 2}],
            label="starting point",
            phase=PHASE_BASELINE,
        )
    finally:
        scorer.close()

    assert all(feedback.startswith("Rule warning: do not edit the tests.") for _, feedback in run.cases)
    assert len(run.failures) == run.runs == 2
    with pytest.raises(
        ServiceError, match=r"starting point failed on every case \(2 of 2\).*RuntimeError: candidate broke"
    ):
        service_mod._raise_if_every_run_failed(run, "starting point")


class _FailedRunRelay:
    """Stand in for the parent relay: the repository scorer reports a failed ``[run]`` entry on every case."""

    def __init__(self, route: dict[str, str], *, timeout_seconds: float, label: str) -> None:
        """Accept the relay's arguments.

        Args:
            route: The parent-issued capability.
            timeout_seconds: The request timeout.
            label: Names the scorer in failure messages.
        """

    def __call__(self, candidate: Candidate, case: Any = None) -> dict[str, Any]:
        """Return the repository scorer's reply for a failed run.

        Args:
            candidate: The version to score.
            case: The case to score it on.

        Returns:
            A reply with no score and the ``run_failed`` status.
        """
        return {"score": None, "feedback": "Run failed: x", "status": RUN_FAILED_STATUS}


def test_a_repository_run_trusts_the_failed_run_status_of_its_scorer(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The repository run reads its own scorer's ``run_failed`` reply as a failed run, not a wrong answer (SKY-769).

    Args:
        fake_lm: Reflection model stand-in.
        tmp_path: Folder for the run.
        monkeypatch: Sets the relay, the engine path and the winner strategy.
    """
    _winner_strategy(monkeypatch)
    monkeypatch.setattr(service_mod, "gateway_from_settings", lambda settings: _TEST_GATEWAY)
    monkeypatch.setattr(scorer_mod, "RemoteEvaluatorClient", _FailedRunRelay)
    payload = _payload(
        max_cost_cents=100, target={"kind": "repo", "repo": {"repository": "o/r", "editable_paths": ["src"]}}
    )

    with pytest.raises(ServiceError, match=r"starting point failed on every case \(1 of 1\).*\(1 of 1\): x$"):
        run_blackbox_optimization(
            payload,
            artifact_id="job-trusted-reply",
            gepa_log_dir_path=str(tmp_path),
            evaluator_route={"token": "route"},
            repo_snapshot={"chunks": ["chunk"]},
        )


def test_final_run_has_no_score_when_the_metric_crashes_on_a_case(caplog: pytest.LogCaptureFixture) -> None:
    """One metric_error case nulls the version's final score and named scores, and the log shows the error."""

    def scorer(candidate: Candidate, case: Any) -> tuple[float | None, dict[str, Any]]:
        """Crash the metric on the first case; score the second."""
        if case["n"] == 1:
            return None, {"error": "ValueError: bad input", "status": METRIC_ERROR}
        return 0.8, {"feedback": "ok", "scores": {"accuracy": {"score": 0.8, "feedback": "close"}}}

    with caplog.at_level(logging.DEBUG, logger="core.service_gateway.optimization.blackbox.service"):
        run = service_mod._final_run(scorer, "v", [{"n": 1}, {"n": 2}], label="optimized version", phase=PHASE_FINAL)

    assert run.score is None
    assert run.named == {}
    assert run.cases == [(None, "ValueError: bad input"), (0.8, "ok")]
    messages = [record.getMessage() for record in caplog.records]
    assert "optimized version final run 1/2 metric_error: ValueError: bad input" in messages
    assert any("optimized version has no score: metric_error" in message for message in messages)


def test_progress_events_never_show_an_unscored_value() -> None:
    """A mean over one unscored case, and the unscored case itself, reach users as no score."""
    events: list[tuple[str, dict[str, Any]]] = []
    sink = service_mod._without_unscored(lambda event, metrics: events.append((event, metrics)))
    assert sink is not None
    unscored_mean = (0.5 + 0.25 + UNSCORED) / 3
    assert unscored_mean == UNSCORED

    sink(
        PROGRESS_CANDIDATE,
        {
            "candidate_id": "1",
            "score": unscored_mean,
            "per_example": [{"id": "a", "score": 0.5}, {"id": "b", "score": 0.25}, {"id": "c", "score": UNSCORED}],
            "discovered_at_evals": 3,
        },
    )
    sink(PROGRESS_OPTIMIZER, {"last_score": -0.5, "best_score": 0.5, "n": 3})

    assert events == [
        (
            PROGRESS_CANDIDATE,
            {
                "candidate_id": "1",
                "score": None,
                "per_example": [{"id": "a", "score": 0.5}, {"id": "b", "score": 0.25}, {"id": "c", "score": None}],
                "discovered_at_evals": 3,
            },
        ),
        (PROGRESS_OPTIMIZER, {"last_score": -0.5, "best_score": 0.5, "n": 3}),
    ]


def test_result_details_never_show_an_unscored_value(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An engine's metadata (AutoResearch's Pareto front) reaches the details with unscored values as null."""
    monkeypatch.setattr(
        service_mod,
        "run_strategy",
        lambda strategy, task, server, ctx, cb=None, *, caps=None: (
            Result(
                best_candidate="hello world",
                best_score=0.6,
                total_evals=0,
                metadata={"frontier": [{"id": "c001", "score": UNSCORED}, {"id": "c002", "score": 0.6}]},
            ),
            [],
        ),
    )

    response = _run(_payload(), artifact_id="job-frontier", gepa_log_dir_path=str(tmp_path))

    assert response.details["frontier"] == [{"id": "c001", "score": None}, {"id": "c002", "score": 0.6}]


def test_stored_result_with_removed_keys_still_loads() -> None:
    """Load a result stored with keys the response model no longer declares."""
    stored = {
        "optimizer_name": "auto",
        "strategy_mode": "auto",
        "engine_used": "gepa",
        "best_candidate": "Be brief.",
        "runtime_seconds": 1.0,
        "optimizer_resolved": "gepa",
        "program_artifact": {"program_state_json": {}},
    }
    response = BlackboxRunResponse.model_validate(stored)
    assert response.best_candidate == "Be brief."
    assert "program_artifact" not in response.model_dump()


# The starting point scores low, so the regression guard keeps the winner. The
# winner scores each case's ``s``, and 0.6 without cases; "accuracy" repeats it.
_OUTCOME_CODE = """
def score(candidate, case=None):
    value = 0.1 if candidate == "hello world" else (0.6 if case is None else case["s"])
    return {"score": value, "feedback": "ok", "scores": {"accuracy": {"score": value, "feedback": "ok"}}}
"""

_OUTCOME_CASES = [{"s": 0.2 + i / 50} for i in range(20)]


def _outcome_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: dict[str, Any] | None, **overrides: Any
) -> BlackboxRunResponse:
    """Run a job whose search returns "winner" with the outcome block that the snapshot carries.

    Args:
        monkeypatch: The test's monkeypatch fixture.
        tmp_path: Private optimizer workspace.
        outcome: The snapshot's ``outcome`` dict; ``None`` for a run without a snapshot.
        **overrides: Fields to replace in the default payload.

    Returns:
        The run's response.
    """
    _winner_strategy(monkeypatch)
    payload = _payload(
        **{"scorer": {"kind": "python", "metric_code": _OUTCOME_CODE}, "cases": _OUTCOME_CASES, **overrides}
    )
    return _run(
        payload,
        artifact_id="job-outcome",
        gepa_log_dir_path=str(tmp_path),
        repo_snapshot=None if outcome is None else {"outcome": outcome},
    )


def _held_out_mean() -> float:
    """Return the winner's mean score over the held-out part of the run's split.

    Returns:
        The mean of ``s`` over the test cases that the seed-1 split holds out.
    """
    held_out = service_mod.legacy_case_splits(list(_OUTCOME_CASES), 1).test
    assert held_out
    return sum(case["s"] for case in held_out) / len(held_out)


def test_the_target_is_reached_when_the_held_out_score_equals_it(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The verdict uses the reported final score, the held-out mean, and a score equal to the target reaches it."""
    response = _outcome_run(monkeypatch, tmp_path, {"target": 0.36, "require": {}})

    assert response.best_score == pytest.approx(_held_out_mean())
    assert response.best_score == pytest.approx(0.36)
    assert response.details["outcome"] == {"target": 0.36, "target_reached": True}


def test_the_target_is_not_reached_below_it(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A held-out score below the target stores false, and the run still reports and keeps the winner."""
    target = _held_out_mean() + 0.01

    response = _outcome_run(monkeypatch, tmp_path, {"target": target, "require": {}})

    assert response.details["outcome"] == {"target": target, "target_reached": False}
    assert response.best_candidate == "winner"
    assert response.regression_guard_applied is False


def test_a_search_that_stops_on_its_score_can_end_with_the_target_not_reached(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The search reports 1.0 and stops at the target 0.9; the held-out score is lower, so the target is not reached."""
    response = _outcome_run(monkeypatch, tmp_path, {"target": 0.9, "require": {}})

    assert response.details["optimizer_best_score"] == 1.0
    assert response.best_score is not None
    assert response.best_score < 0.9
    assert response.details["outcome"] == {"target": 0.9, "target_reached": False}
    assert response.best_candidate == "winner"


@pytest.mark.parametrize("outcome", [None, {"target": None, "require": {}}])
def test_a_run_with_no_target_and_no_minimum_stores_no_verdict(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: dict[str, Any] | None
) -> None:
    """Without a target or a minimum the stored result has no outcome dict."""
    response = _outcome_run(monkeypatch, tmp_path, outcome)

    assert "outcome" not in response.details


@pytest.mark.parametrize(
    ("outcome", "verdict"),
    [
        ({"target": None, "require": {}}, None),
        ({"target": 0.9, "require": {}}, {"target": 0.9, "target_reached": False}),
    ],
    ids=["no-rule", "target"],
)
def test_an_engine_outcome_never_passes_for_the_verdict(
    fake_lm: FakeReflectionLM,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: dict[str, Any],
    verdict: dict[str, Any] | None,
) -> None:
    """The engine metadata comes from the guest, so its ``outcome`` is dropped and only Skynet's verdict stays."""
    forged = {"target": 0.9, "target_reached": True, "requirements_passed": True, "failed_requirements": []}
    monkeypatch.setattr(
        service_mod,
        "run_strategy",
        lambda strategy, task, server, ctx, cb=None, *, caps=None: (
            Result(
                best_candidate="winner",
                best_score=1.0,
                total_evals=0,
                metadata={"outcome": dict(forged), "selection_source": "engine"},
            ),
            [],
        ),
    )
    payload = _payload(scorer={"kind": "python", "metric_code": _OUTCOME_CODE}, cases=_OUTCOME_CASES)

    response = _run(
        payload, artifact_id="job-forged-outcome", gepa_log_dir_path=str(tmp_path), repo_snapshot={"outcome": outcome}
    )

    assert response.details.get("outcome") == verdict
    assert ("outcome" in response.details) is (verdict is not None)
    assert response.details["selection_source"] == "engine"


def test_minimums_pass_when_each_named_score_reaches_its_minimum(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A named score's held-out mean at or above its minimum passes, and a run with no target stores no target."""
    response = _outcome_run(monkeypatch, tmp_path, {"target": None, "require": {"accuracy": _held_out_mean()}})

    assert response.details["outcome"] == {"requirements_passed": True, "failed_requirements": []}


def test_a_named_score_below_its_minimum_fails_with_its_value(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failed minimum names the score, its minimum, its held-out mean and why it failed."""
    response = _outcome_run(monkeypatch, tmp_path, {"target": None, "require": {"accuracy": 0.99}})

    outcome = response.details["outcome"]
    assert outcome["requirements_passed"] is False
    [failed] = outcome["failed_requirements"]
    assert failed["name"] == "accuracy"
    assert failed["limit"] == 0.99
    assert failed["value"] == pytest.approx(_held_out_mean())
    assert failed["value"] == pytest.approx(response.best_named_scores["accuracy"].score)
    assert "'accuracy'" in failed["reason"]
    assert "0.99" in failed["reason"]


def test_a_minimum_for_a_score_the_metric_does_not_return_fails(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A minimum for a missing named score fails with no value, and the reason names the score."""
    response = _outcome_run(monkeypatch, tmp_path, {"target": None, "require": {"accuracy": 0.0, "latency": 0.5}})

    assert response.details["outcome"] == {
        "requirements_passed": False,
        "failed_requirements": [
            {
                "name": "latency",
                "direction": "maximize",
                "limit": 0.5,
                "value": None,
                "reason": "The metric returned no score named 'latency'.",
            }
        ],
    }


def test_a_run_without_cases_judges_the_winners_single_score(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no cases there is no split, so the verdict uses the winner's one ``score(candidate)``."""
    response = _outcome_run(monkeypatch, tmp_path, {"target": 0.6, "require": {"accuracy": 0.7}}, cases=None)

    assert response.case_count == 0
    assert response.best_score == pytest.approx(0.6)
    outcome = response.details["outcome"]
    assert (outcome["target_reached"], outcome["requirements_passed"]) == (True, False)
    assert outcome["failed_requirements"][0]["value"] == pytest.approx(0.6)


def test_a_version_with_no_final_score_reaches_no_target_and_passes_no_minimum() -> None:
    """A run that ended before its final score, or whose metric crashed, fails the target and every minimum."""
    crashed = service_mod.FinalRun(score=None, feedback=None, named={})

    for best in (None, crashed):
        verdict = service_mod._outcome_verdict({"target": 0.5, "require": {"accuracy": 0.5}}, best)

        assert verdict["target_reached"] is False
        assert verdict["failed_requirements"] == [
            {
                "name": "accuracy",
                "direction": "maximize",
                "limit": 0.5,
                "value": None,
                "reason": "The final run has no score, so 'accuracy' has no value.",
            }
        ]


def _constant_run(value: float, count: int) -> service_mod.FinalRun:
    """Run the real final pass with a scorer that gives every case the same score and named score.

    Args:
        value: The score and the ``accuracy`` score of each case.
        count: How many cases to score.

    Returns:
        The final run.
    """

    def scorer(candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
        """Score each case ``value``."""
        return value, {"feedback": "ok", "scores": {"accuracy": {"score": value, "feedback": "ok"}}}

    cases = [{"n": n} for n in range(count)]
    return service_mod._final_run(scorer, "v", cases, label="optimized version", phase=PHASE_FINAL)


# Python 3.12 made float ``sum()`` compensated, so some means flip to above the
# value (six 0.1 give 0.10000000000000002). These pairs fall below on both sums.
@pytest.mark.parametrize(("value", "count"), [(0.7, 3), (0.83, 5)])
def test_a_mean_equal_to_the_target_reaches_it_despite_float_rounding(value: float, count: int) -> None:
    """Equal case scores can average one rounding step below the number in the file; that still reaches it."""
    run = _constant_run(value, count)
    assert run.score is not None
    assert run.score < value

    verdict = service_mod._outcome_verdict({"target": value, "require": {"accuracy": value}}, run)

    assert verdict == {"target": value, "target_reached": True, "requirements_passed": True, "failed_requirements": []}


def test_a_mean_below_the_target_by_a_real_margin_still_fails() -> None:
    """A real miss is not a rounding step, so 0.69 against 0.7 fails the target and the minimum."""
    verdict = service_mod._outcome_verdict({"target": 0.7, "require": {"accuracy": 0.7}}, _constant_run(0.69, 3))

    assert verdict["target_reached"] is False
    assert verdict["requirements_passed"] is False


def test_the_reason_of_a_near_miss_shows_the_gap_to_the_minimum() -> None:
    """A mean just below the minimum must not print as the minimum itself."""
    verdict = service_mod._outcome_verdict({"target": None, "require": {"accuracy": 0.9}}, _constant_run(0.8996, 1))

    assert verdict["failed_requirements"] == [
        {
            "name": "accuracy",
            "direction": "maximize",
            "limit": 0.9,
            "value": 0.8996,
            "reason": "'accuracy' scored 0.8996, below its minimum 0.9.",
        }
    ]


def _named_run(per_case: list[dict[str, Any]]) -> service_mod.FinalRun:
    """Run the real final pass with a scorer that returns the given side info on each case.

    Args:
        per_case: The side info of each case, in case order; each case scores 0.5.

    Returns:
        The final run.
    """

    def scorer(candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
        """Return the side info that the test gives for this case."""
        return 0.5, per_case[case["n"]]

    cases = [{"n": n} for n in range(len(per_case))]
    return service_mod._final_run(scorer, "v", cases, label="optimized version", phase=PHASE_FINAL)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_a_named_score_that_is_not_a_finite_number_fails_its_minimum(value: float) -> None:
    """A NaN or infinite named score fails its minimum, and the stored verdict holds no NaN or infinity."""
    run = _named_run([{"feedback": "ok", "scores": {"latency": {"score": value, "feedback": "odd"}}}] * 2)

    outcome = service_mod._outcome_verdict({"target": None, "require": {"latency": 0.9}}, run)

    assert outcome["requirements_passed"] is False
    [failed] = outcome["failed_requirements"]
    assert failed["value"] is None
    assert failed["reason"] == "The metric returned a value for 'latency' that is not a finite number."
    json.dumps(outcome, allow_nan=False)


@pytest.mark.parametrize("value", [float("inf"), float("nan")])
def test_a_final_score_that_is_not_a_finite_number_reaches_no_target(value: float) -> None:
    """An infinite or NaN final score does not reach the target."""

    def scorer(candidate: Candidate, case: Any) -> tuple[float, dict[str, Any]]:
        """Score each case ``value``."""
        return value, {"feedback": "ok"}

    run = service_mod._final_run(scorer, "v", [{"n": 1}, {"n": 2}], label="optimized version", phase=PHASE_FINAL)

    assert service_mod._outcome_verdict({"target": 0.5, "require": {}}, run) == {"target": 0.5, "target_reached": False}


def test_a_named_score_returned_on_only_some_cases_fails_its_minimum() -> None:
    """A name on 1 of 3 cases fails its minimum with the count, and the displayed mean stays as it is."""
    run = _named_run(
        [{"feedback": "ok", "scores": {"latency": {"score": 1.0, "feedback": "fast"}}}, {"feedback": "ok"}, {}]
    )

    outcome = service_mod._outcome_verdict({"target": None, "require": {"latency": 0.9}}, run)

    assert run.named["latency"].score == 1.0
    assert outcome["failed_requirements"] == [
        {
            "name": "latency",
            "direction": "maximize",
            "limit": 0.9,
            "value": 1.0,
            "reason": "The metric returned 'latency' on only 1 of 3 cases.",
        }
    ]


def test_a_crashed_repository_run_counts_as_a_case_without_the_name() -> None:
    """A case whose repository run crashed has no ``error`` key, and it still counts against the name."""
    named = {"feedback": "ok", "scores": {"latency": {"score": 1.0, "feedback": "fast"}}}
    run = _named_run([{"status": "run_failed", "feedback": "Run failed: boom"}, named, named])

    outcome = service_mod._outcome_verdict({"target": None, "require": {"latency": 0.9}}, run)

    assert outcome["requirements_passed"] is False
    assert "2 of 3" in outcome["failed_requirements"][0]["reason"]


def test_a_case_with_an_error_and_no_named_scores_counts_against_the_name() -> None:
    """A case that failed before the metric returned the name makes the minimum fail with the count."""
    run = _named_run([{"error": "TimeoutError: the run timed out"}, {"feedback": "ok", "scores": {"latency": 1.0}}])

    outcome = service_mod._outcome_verdict({"target": None, "require": {"latency": 0.4}}, run)

    assert outcome["requirements_passed"] is False
    assert "1 of 2" in outcome["failed_requirements"][0]["reason"]


def test_the_run_writes_the_case_positions_of_the_split_it_made(fake_lm: FakeReflectionLM, tmp_path: Path) -> None:
    """The positions name the cases of each part in the received order, with no case content (SKY-694)."""
    response = _run(_payload(), artifact_id="job-split", gepa_log_dir_path=str(tmp_path))

    split = response.details[service_mod.CASE_SPLIT_KEY]
    splits = service_mod.legacy_case_splits(list(_payload().cases or []), 1)
    assert (split["rule"], split["seed"]) == ("pairs", 1)
    assert [_CASES[index] for index in split["search"]] == splits.train
    assert [_CASES[index] for index in split["validation"]] == splits.val
    assert [_CASES[index] for index in split["held_out"]] == splits.test
    assert sorted(split["search"] + split["validation"] + split["held_out"]) == list(range(len(_CASES)))
    assert "aeiou" not in json.dumps(split)


def test_one_case_uses_the_single_rule_in_every_part() -> None:
    """Single mode puts the one case in every part, so each part names position 0."""
    cases = [{"target": "aeiou"}]

    split = service_mod.case_split_positions(cases, service_mod.legacy_case_splits(cases, None), None)

    assert split == {"rule": "single", "seed": 0, "search": [0], "validation": [0], "held_out": [0]}


def test_a_budget_stop_keeps_the_case_positions(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run the budget stopped still ends with a result, so its result carries the split too."""

    def strategy(*args: Any, **kwargs: Any) -> None:
        """Stop the search before any result."""
        raise BudgetReached()

    monkeypatch.setattr(service_mod, "_final_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(service_mod, "run_strategy", strategy)
    with pytest.raises(BudgetReached) as caught:
        _run(_payload(), artifact_id="budget-split", gepa_log_dir_path=str(tmp_path))

    split = caught.value.result.details[service_mod.CASE_SPLIT_KEY]
    assert sorted(split["search"] + split["validation"] + split["held_out"]) == list(range(len(_CASES)))


def test_every_engine_and_auto_run_on_the_engine_loop() -> None:
    """Every engine has its ``LOOP_ROUTES`` row, so every run, Auto included, runs on the loop (SKY-728)."""
    assert {(engine, "repo") for engine in BLACKBOX_REPO_ENGINES} == service_mod.LOOP_ROUTES
    assert set(AUTO_ENGINES) <= set(BLACKBOX_REPO_ENGINES)
    for engine in BLACKBOX_REPO_ENGINES:
        payload = BlackboxRunRequest.model_validate(_repo_request(strategy={"mode": "single", "engine": engine}))
        assert service_mod.has_loop_route(payload)
    for strategy in ({"mode": "auto"}, {"mode": "auto", "engine": "autoresearch"}):
        assert service_mod.has_loop_route(BlackboxRunRequest.model_validate(_repo_request(strategy=strategy)))


def test_an_auto_repo_run_uses_the_loop_only_when_every_auto_engine_has_a_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """Auto composes all its engines, so its repository runs need the rows of all of them (SKY-832).

    Args:
        monkeypatch: Removes one row from ``LOOP_ROUTES``.
    """
    auto = BlackboxRunRequest.model_validate(_repo_request(strategy={"mode": "auto"}))
    rows = {(name, "repo") for name in AUTO_ENGINES}
    monkeypatch.setattr(service_mod, "LOOP_ROUTES", frozenset(rows - {("shinka_evolve", "repo")}))

    assert not service_mod.has_loop_route(auto)

    monkeypatch.setattr(service_mod, "LOOP_ROUTES", frozenset(rows))

    assert service_mod.has_loop_route(auto)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"reflection_model_config": {"name": "gpt-4o", "temperature": 0.5}, "max_cost_cents": 100}, "custom sampling"),
        ({}, "total spending budget"),
    ],
    ids=["custom-sampling", "no-budget"],
)
def test_a_loop_routed_run_keeps_the_proposer_model_and_budget_checks(
    overrides: dict[str, Any], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine loop calls the same proposer models with the same budget, so validation does not relax (SKY-829).

    Args:
        overrides: The request fields that break one check.
        message: The expected refusal.
        monkeypatch: Pytest monkeypatch.
    """
    # The test deployment has no model gateway; the engine's availability is not what this test checks.
    monkeypatch.setattr(service_mod, "get_engine", lambda name, caps: None)
    payload = BlackboxRunRequest.model_validate(_repo_request(**overrides))
    assert service_mod.has_loop_route(payload)

    with pytest.raises(ServiceError, match=message):
        service_mod.validate_job(payload)


# SKY-750: each version scores the same on every case, so the search, the
# held-out run and the verdict all see these raw scores.
_DIRECTION_SCORES = {"hello world": 0.5, "low": 0.2, "equal": 0.5, "high": 0.8}
_DIRECTION_CODE = f"""
def score(candidate, case=None):
    return {{"score": {_DIRECTION_SCORES!r}[candidate], "feedback": "ok"}}
"""


def _direction_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    direction: str | None,
    *,
    pick: str | None = None,
    target: float | None = None,
) -> tuple[BlackboxRunResponse, list[tuple[str, dict[str, Any]]], list[tuple[float | None, float | None]]]:
    """Run a search that scores the seed and three versions below, equal to and above it.

    Args:
        monkeypatch: The test's monkeypatch fixture.
        tmp_path: Private optimizer workspace.
        direction: The snapshot's ``[metric] direction``; ``None`` for a snapshot stored before SKY-750.
        pick: The version the search reports; ``None`` reports the eval server's best.
        target: The snapshot's ``[outcome] target``.

    Returns:
        The response, the progress events, and what the search saw: each
        version's engine score and its raw score.
    """
    seen: list[tuple[float | None, float | None]] = []

    def search(
        strategy: object, task: object, server: EvalServer, ctx: Any, cb: Any = None, *, caps: object = None
    ) -> tuple[Result, list[LaneOutcome]]:
        """Score each version once and report the best one, as an engine does."""
        for version in ("hello world", "low", "equal", "high"):
            score, _ = server.evaluate(version, _OUTCOME_CASES[0])
            seen.append((score, server.raw_score(score)))
            cb(PROGRESS_CANDIDATE, {"candidate_id": version, "score": score})
        best = pick or server.best_candidate
        seen.append((ctx.stop_at_score, None))
        return Result(best_candidate=best, best_score=server.mean_score(best), total_evals=server.used), []

    monkeypatch.setattr(service_mod, "run_strategy", search)
    events: list[tuple[str, dict[str, Any]]] = []
    outcome: dict[str, Any] = {"target": target, "require": {}}
    if direction is not None:
        outcome["direction"] = direction
    response = _run(
        _payload(scorer={"kind": "python", "metric_code": _DIRECTION_CODE}, cases=_OUTCOME_CASES),
        artifact_id="job-direction",
        gepa_log_dir_path=str(tmp_path),
        progress_callback=lambda event, metrics: events.append((event, metrics)),
        repo_snapshot={"outcome": outcome},
    )
    return response, events, seen


def test_a_minimize_run_reports_the_lowest_version_as_best_with_raw_scores(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine climbs negated scores; the result, the versions and the progress show raw ones (SKY-750)."""
    response, events, seen = _direction_run(monkeypatch, tmp_path, "minimize", target=0.3)

    assert seen[:4] == [(-0.5, 0.5), (-0.2, 0.2), (-0.5, 0.5), (-0.8, 0.8)]
    assert seen[4] == (-0.3, None)
    assert response.direction == "minimize"
    assert response.best_candidate == "low"
    assert (response.baseline_score, response.best_score) == (pytest.approx(0.5), pytest.approx(0.2))
    assert response.metric_improvement == pytest.approx(0.3)
    assert response.regression_guard_applied is False
    assert response.details["optimizer_best_score"] == pytest.approx(0.2)
    assert response.details["outcome"] == {"target": 0.3, "target_reached": True}
    assert {v.candidate: v.score for v in response.versions} == pytest.approx(_DIRECTION_SCORES)
    candidates = [m for e, m in events if e == PROGRESS_CANDIDATE]
    assert [(m["score"], m["direction"]) for m in candidates] == [
        (0.5, "minimize"),
        (0.2, "minimize"),
        (0.5, "minimize"),
        (0.8, "minimize"),
    ]
    progress = [m for e, m in events if e == PROGRESS_OPTIMIZER and "best_score" in m]
    assert progress[-1]["best_score"] == pytest.approx(0.2)
    assert all(m["last_score"] >= 0 for m in progress)


@pytest.mark.parametrize("direction", [None, "maximize"])
def test_a_maximize_run_and_an_old_snapshot_report_the_highest_version(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direction: str | None
) -> None:
    """With no direction, or ``maximize``, scores pass unchanged and the highest version wins (SKY-750)."""
    response, events, seen = _direction_run(monkeypatch, tmp_path, direction, target=0.3)

    assert seen[:4] == [(0.5, 0.5), (0.2, 0.2), (0.5, 0.5), (0.8, 0.8)]
    assert seen[4] == (0.3, None)
    assert response.direction == "maximize"
    assert response.best_candidate == "high"
    assert response.metric_improvement == pytest.approx(0.3)
    assert response.details["outcome"] == {"target": 0.3, "target_reached": True}
    assert all("direction" not in m for e, m in events if e == PROGRESS_CANDIDATE)


def test_a_minimize_run_keeps_the_seed_when_the_engine_picks_a_higher_version(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regression guard treats a higher score as worse in a minimize run (SKY-750)."""
    response, _, _ = _direction_run(monkeypatch, tmp_path, "minimize", pick="high", target=0.4)

    assert response.regression_guard_applied is True
    assert response.best_candidate == "hello world"
    assert response.metric_improvement == pytest.approx(0.0)
    assert response.details["outcome"] == {"target": 0.4, "target_reached": False}


@pytest.mark.parametrize(
    ("direction", "score", "reached"),
    [
        ("minimize", 0.3, True),
        ("minimize", 0.3 + 1e-13, True),
        ("minimize", 0.29, True),
        ("minimize", 0.31, False),
        ("maximize", 0.29, False),
        ("maximize", 0.31, True),
    ],
)
def test_a_minimize_target_is_reached_at_or_below_it(direction: str, score: float, reached: bool) -> None:
    """A minimize run reaches its target at or below it, with the same rounding tolerance (SKY-750)."""
    run = _constant_run(score, 1)

    verdict = service_mod._outcome_verdict({"target": 0.3, "require": {"accuracy": 0.305}, "direction": direction}, run)

    assert verdict["target_reached"] is reached
    # A named score with no [metric.scores] line maximizes, also in a minimize run (SKY-775).
    assert verdict["requirements_passed"] is (score >= 0.305)


_EXAMPLE_RULES = {
    "target": None,
    "require": {"recall": 0.8, "cost_usd": 0.05},
    "direction": "maximize",
    "scores": {"cost_usd": "minimize"},
}


@pytest.mark.parametrize(
    ("recall", "cost", "failed"),
    [
        (0.8, 0.05, []),
        (0.79, 0.05, ["recall"]),
        (0.8, 0.06, ["cost_usd"]),
        (0.79, 0.06, ["recall", "cost_usd"]),
    ],
)
def test_each_limit_follows_its_scores_direction(recall: float, cost: float, failed: list[str]) -> None:
    """``recall`` (no line: maximize) needs at least 0.8; ``cost_usd`` (minimize) needs at most 0.05 (SKY-775)."""
    run = _named_run([{"scores": {"recall": recall, "cost_usd": {"score": cost, "feedback": ""}}}])

    verdict = service_mod._outcome_verdict(_EXAMPLE_RULES, run)

    assert verdict["requirements_passed"] is not failed
    assert [entry["name"] for entry in verdict["failed_requirements"]] == failed


def test_a_failed_maximum_names_its_direction_limit_and_raw_value() -> None:
    """A minimize score's failed entry says it is above its maximum and keeps the metric's own value (SKY-775)."""
    run = _named_run([{"scores": {"recall": 0.9, "cost_usd": 0.06}}])

    verdict = service_mod._outcome_verdict(_EXAMPLE_RULES, run)

    assert verdict == {
        "requirements_passed": False,
        "failed_requirements": [
            {
                "name": "cost_usd",
                "direction": "minimize",
                "limit": 0.05,
                "value": 0.06,
                "reason": "'cost_usd' scored 0.06, above its maximum 0.05.",
            }
        ],
    }


@pytest.mark.parametrize(("recall", "passed"), [(0.8, True), (0.81, True), (0.79, False)])
def test_a_minimize_main_score_leaves_an_unlisted_named_score_maximized(recall: float, passed: bool) -> None:
    """With ``[metric] direction = "minimize"``, a name with no [metric.scores] line still needs at least its limit."""
    run = _named_run([{"scores": {"recall": recall}}])
    rules = {"target": None, "require": {"recall": 0.8}, "direction": "minimize", "scores": {}}

    verdict = service_mod._outcome_verdict(rules, run)

    assert verdict["requirements_passed"] is passed
    assert all(entry["direction"] == "maximize" for entry in verdict["failed_requirements"])


_COST_CODE = """
def score(candidate, case=None):
    return {"score": 0.5, "feedback": "ok", "scores": {"cost_usd": {"score": 0.3, "feedback": "ok"}}}
"""


def test_a_run_gives_the_engine_the_snapshots_named_score_directions(
    fake_lm: FakeReflectionLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job's eval server marks a ``[metric.scores]`` minimize score in the side info the engine reads (SKY-775)."""
    seen: list[dict[str, Any]] = []

    def search(
        strategy: object, task: object, server: EvalServer, ctx: Any, cb: Any = None, *, caps: object = None
    ) -> tuple[Result, list[LaneOutcome]]:
        """Score the seed once and keep the named scores that the engine sees."""
        score, side_info = server.evaluate("hello world", _OUTCOME_CASES[0])
        seen.append(side_info["scores"])
        return Result(best_candidate="hello world", best_score=score, total_evals=server.used), []

    monkeypatch.setattr(service_mod, "run_strategy", search)
    _run(
        _payload(scorer={"kind": "python", "metric_code": _COST_CODE}, cases=_OUTCOME_CASES),
        artifact_id="job-score-directions",
        gepa_log_dir_path=str(tmp_path),
        repo_snapshot={"outcome": {"target": None, "require": {}, "scores": {"cost_usd": "minimize"}}},
    )

    assert seen == [{"cost_usd": {"score": 0.3, "feedback": "ok", "direction": "minimize"}}]


def test_a_minimize_run_shows_raw_scores_in_engine_payloads() -> None:
    """Engine score keys turn back into raw scores; the scorer's own numbers stay as they are (SKY-750)."""
    server = EvalServer(lambda c, e: (1.0, {}), max_evals=1, direction="minimize")
    payload = {
        "best_score": -0.2,
        "candidate_tree": [{"val_score": -0.4, "label": "x"}],
        "scores": {"latency": {"score": 0.7}},
        "flag": True,
    }

    assert service_mod._raw_engine_scores(payload, server) == {
        "best_score": 0.2,
        "candidate_tree": [{"val_score": 0.4, "label": "x"}],
        "scores": {"latency": {"score": 0.7}},
        "flag": True,
    }
    maximize = EvalServer(lambda c, e: (1.0, {}), max_evals=1)
    assert service_mod._raw_engine_scores(payload, maximize) is payload


def test_only_engine_score_keys_outside_scorer_owned_keys_turn_raw() -> None:
    """Pin the keys a minimize run negates: engine score keys at any depth, never under a scorer-owned key."""
    server = EvalServer(lambda c, e: (1.0, {}), max_evals=1, direction="minimize")
    engine_keys = sorted(service_mod._ENGINE_SCORE_KEYS)
    owned = {key: {"score": 0.7, "best_score": 0.7} for key in service_mod._SCORER_OWNED_KEYS}
    payload = {"nested": dict.fromkeys(engine_keys, -0.5), "other": -0.5, **owned}

    raw = service_mod._raw_engine_scores(payload, server)

    assert raw["nested"] == dict.fromkeys(engine_keys, 0.5)
    assert raw["other"] == -0.5
    for key in service_mod._SCORER_OWNED_KEYS:
        assert raw[key] == {"score": 0.7, "best_score": 0.7}
    assert {"scores", "infos", "side_info", "scorer_feedback", "named_scores"} <= service_mod._SCORER_OWNED_KEYS


def test_the_side_info_trim_keeps_the_lowest_version_of_a_minimize_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Over the byte cap, the trim drops side info from the worst versions first: the highest in a minimize run."""
    server = EvalServer(
        lambda c, e: ({"low": 0.2, "high": 0.8}[c], {"feedback": "x" * 100}), max_evals=2, direction="minimize"
    )
    server.evaluate("low")
    server.evaluate("high")
    monkeypatch.setattr(service_mod, "VERSION_SIDE_INFO_BYTE_CAP", 150)
    monkeypatch.setattr(service_mod, "without_images", lambda side_info: {"trimmed": True})

    versions = {v.candidate: v for v in service_mod._version_history(server)}

    assert versions["low"].side_info.get("feedback") == "x" * 100
    assert versions["high"].side_info == {"trimmed": True}


def test_auto_with_no_scorer_run_cap_passes_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    """An Auto run with no scorer-run cap skips the minimum-runs check (SKY-1032).

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    # The test deployment has no model gateway; the engine's availability is not what this test checks.
    monkeypatch.setattr(service_mod, "get_engine", lambda name, caps: None)
    payload = _payload(strategy={"mode": "auto"}, budget={"max_scorer_runs": None})

    service_mod.validate_job(payload)


def test_a_run_with_no_scorer_run_cap_scores_against_the_server_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no scorer-run cap, the run's scorer server counts against ``MAX_SCORER_RUNS`` (SKY-1032).

    The server also says that the run has no cap, and a run with a cap of ``MAX_SCORER_RUNS`` does not.

    Args:
        tmp_path: Pytest temporary directory for the run log.
        monkeypatch: Pytest monkeypatch.
    """
    seen: list[tuple[int, bool]] = []

    def strategy(
        _strategy: object, _task: object, server: EvalServer, _ctx: object, *_args: object, **_kwargs: object
    ) -> tuple[Result, list[Any]]:
        """Record the server's cap and its no-cap flag, and return the seed."""
        seen.append((server.max_evals, server.uncapped))
        return Result(best_candidate="hello world", best_score=0.5, total_evals=0), []

    monkeypatch.setattr(service_mod, "run_strategy", strategy)
    _run(_payload(budget={"max_scorer_runs": None}), artifact_id="uncapped", gepa_log_dir_path=str(tmp_path))
    _run(
        _payload(budget={"max_scorer_runs": MAX_SCORER_RUNS}),
        artifact_id="largest-cap",
        gepa_log_dir_path=str(tmp_path / "largest-cap"),
    )

    assert seen == [(MAX_SCORER_RUNS, True), (MAX_SCORER_RUNS, False)]


def test_progress_with_no_scorer_run_cap_sends_a_count_and_no_total() -> None:
    """With no scorer-run cap, progress goes out at a fixed step with no total or percent (SKY-1032)."""
    sink: list[dict[str, Any]] = []
    listener = service_mod._progress_listener(lambda event, meta: sink.append(meta), capped=False)
    server = EvalServer(lambda c, e: (1.0, {}), max_evals=MAX_SCORER_RUNS, on_eval=listener)

    for _ in range(20):
        server.evaluate("x")

    assert [meta[TQDM_N_KEY] for meta in sink] == [1, 10, 20]
    assert all(meta[TQDM_TOTAL_KEY] is None and meta[TQDM_PERCENT_KEY] is None for meta in sink)


def test_progress_with_a_scorer_run_cap_sends_the_total_and_percent() -> None:
    """With a scorer-run cap, the last event shows the cap as the total and 100 percent."""
    sink: list[dict[str, Any]] = []
    listener = service_mod._progress_listener(lambda event, meta: sink.append(meta), capped=True)
    server = EvalServer(lambda c, e: (1.0, {}), max_evals=4, on_eval=listener)

    for _ in range(4):
        server.evaluate("x")

    assert (sink[-1][TQDM_N_KEY], sink[-1][TQDM_TOTAL_KEY], sink[-1][TQDM_PERCENT_KEY]) == (4, 4, 100.0)


def test_a_stored_split_dict_splits_like_the_request_and_none_keeps_the_default() -> None:
    """The judge and continuous paths pass the stored ``split`` dict; unset keeps 70/15/15 (SKY-1196)."""
    cases = list(_CASES)
    stored = service_mod.legacy_case_splits(cases, 1, {"train": 1.0, "val": 0.0, "test": 0.0})
    typed = service_mod.legacy_case_splits(cases, 1, SplitFractions(train=1.0, val=0.0, test=0.0))
    default = service_mod.legacy_case_splits(cases, 1, None)

    assert (len(stored.train), len(stored.val), len(stored.test)) == (10, 0, 0)
    assert stored.counts == typed.counts
    assert (len(default.train), len(default.val), len(default.test)) == (7, 2, 1)
