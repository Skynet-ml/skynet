"""Tests for the hardening job's pod-safe claim, lease, budget hold and commit pin (SKY-369)."""

from __future__ import annotations

import contextlib
import functools
import json
import math
import shlex
import tarfile
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from core.api.errors import DomainError
from core.billing.budgets import BudgetService
from core.billing.model_gateway import ROUTE_KEY, ModelGateway
from core.billing.operation_pricing import ChargePolicy, operation_quote
from core.billing.runtime import PaidResult, generation_operation_key
from core.billing.signals import TRAFFIC_UNMEASURED, TRAFFIC_USED, BudgetReached
from core.config import app_env, settings
from core.models.hardening import HardeningExploit, HardeningJob, HardeningJobModel, HardeningRound, HardeningSession
from core.service_gateway.optimization.blackbox import runner as runner_module
from core.service_gateway.optimization.blackbox.hardening import AttackFailedError, _draft_fix, _measure, new_job
from core.service_gateway.optimization.blackbox.repo_constraints import ConstraintsError
from core.service_gateway.optimization.blackbox.repo_scorer import RUN_FAILED, RepoScorer
from core.service_gateway.optimization.blackbox.repo_workspace import WORK_DIR
from core.service_gateway.optimization.blackbox.sandbox import LocalSubprocessRuntime, LocalSubprocessSession
from core.service_gateway.tests.chat_shell_box import without_root_rights
from core.storage.models import (
    AgentConversationModel,
    Base,
    BillingCustomerModel,
    BillingProviderKeyModel,
    ExecutionBudgetModel,
    ExecutionOperationModel,
    ExecutionUsageEvidenceModel,
    JobModel,
    WalletLedgerModel,
)
from core.worker import hardening_runner, hardening_sessions
from core.worker.hardening_job import HardeningWorkspace
from core.worker.hardening_runner import (
    OPEN_STATES,
    HardeningBudget,
    HardeningClaimLostError,
    HardeningMeter,
    RepoHardeningRunner,
    _renew_until,
    claim_hardening_job,
    close_ended_hardening_holds,
    open_hardening_runner,
    operation_key,
    process_next_hardening_job,
    renew_hardening_lease,
    store_hardening_result,
    store_live_sessions,
)

_USER = "alice"
_TARGET = {
    "kind": "repo",
    "repo": {"repository": "octo/bot", "branch": "main", "editable_paths": ["bot"], "secrets": []},
}
_SCORER = {"metric_code": "def score(): return 1\n"}
# A placeholder managed key, so a pass gets past the start checks.
_KEYED = settings.model_copy(update={"openrouter_api_key": SecretStr("test-managed-key")})
TEST_DB_URL = app_env("APP_TEST_DB_URL")
needs_postgres = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_TEST_DB_URL to a disposable PostgreSQL database.",
)
_END_STATUSES = ["done", "clean_stop", "budget_stop", "failed", "preflight_failed", "rejected", "stale"]


@pytest.fixture(autouse=True)
def _local_boxes_run_without_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop the scorer's root flag in a local box, which refuses root on the developer's machine.

    The supervisor then runs as the test's user and starts the entry as that
    user. When the tests run as root, it holds no capability, as in a local Docker box.
    The Docker tests prove the root supervisor and the user switch (SKY-398).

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
        return run(self, shlex.join(without_root_rights(["bash", "--noprofile", "--norc", "-c", command])), **options)

    monkeypatch.setattr(LocalSubprocessSession, "run", without_root)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Create a private job and wallet database for each test.

    Args:
        tmp_path: Pytest temporary folder.

    Yields:
        The engine.
    """
    database = create_engine(f"sqlite:///{tmp_path / 'hardening.db'}", connect_args={"timeout": 10})
    Base.metadata.create_all(database)
    with Session(database) as session:
        session.add(BillingCustomerModel(username=_USER, stripe_customer_id="cus_alice", balance_cents=10_000))
        session.commit()
    yield database
    database.dispose()


def _budget(engine: Engine) -> str:
    """Create the caller's execution budget.

    Args:
        engine: The test engine.

    Returns:
        The budget id.
    """
    return BudgetService(engine=engine).create(_USER, 500, idempotency_key="harden").id


def _seed(
    engine: Engine,
    *,
    binding_id: str | None,
    place: str = "cloud",
    status: str = "preflight",
    scorer: dict[str, Any] | None = None,
    commit: str | None = None,
) -> HardeningJob:
    """Store one queued job.

    Args:
        engine: The test engine.
        binding_id: The job's budget.
        place: Where the job runs.
        status: The stored status.
        scorer: The job's scorer; the default metric when None.
        commit: A pinned commit, if any.

    Returns:
        The stored job.
    """
    job = new_job(attacker_model="m-attack", judge_model="m-judge", place=place, rounds=2, round_cap_usd=1.0)  # type: ignore[arg-type]
    job.status = status  # type: ignore[assignment]
    target = {"kind": "repo", "repo": dict(_TARGET["repo"])}  # type: ignore[call-overload]
    if commit:
        target["repo"]["commit"] = commit
    job.target = target
    job.binding_id = binding_id
    job.scorer = _SCORER if scorer is None else (scorer or None)
    with Session(engine) as session:
        session.add(
            HardeningJobModel(
                id=job.id, username=_USER, draft_id=f"draft-{job.id}", status=status, job=job.model_dump(mode="json")
            )
        )
        session.commit()
    return job


@pytest.fixture
def holds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every hold id the worker's budget returns.

    Args:
        monkeypatch: Pytest monkeypatch.

    Returns:
        The hold ids, in call order.
    """
    seen: list[str] = []
    reserve = HardeningBudget.reserve

    def spy(self: HardeningBudget, job: HardeningJob, hold_usd: float, *, current: str | None = None) -> str:
        """Reserve as the worker does and record the hold.

        Args:
            self: The budget handle.
            job: The job.
            hold_usd: The dollars to hold.
            current: The job's stored hold.

        Returns:
            The open hold id.
        """
        seen.append(reserve(self, job, hold_usd, current=current))
        return seen[-1]

    monkeypatch.setattr(HardeningBudget, "reserve", spy)
    return seen


def _row(engine: Engine, job_id: str) -> HardeningJobModel:
    """Read one job row.

    Args:
        engine: The test engine.
        job_id: The job.

    Returns:
        The row, detached.
    """
    with Session(engine, expire_on_commit=False) as session:
        row = session.get(HardeningJobModel, job_id)
        assert row is not None
        session.expunge(row)
        return row


def _spend(service: BudgetService, budget_id: str, operation_id: str, usd: str, *, key: str = "call") -> None:
    """Charge one managed model call to the job's hold through the meter.

    Args:
        service: The budget service.
        budget_id: The job's budget.
        operation_id: The job's hold.
        usd: The provider cost of the call.
        key: The call's own key on the hold.
    """
    meter = HardeningMeter(
        service,
        operation_id=operation_id,
        username=_USER,
        budget_id=budget_id,
        generation=service.get(budget_id, _USER).generation,
        phase="setup",
    )
    policy = ChargePolicy("managed_model")
    quote = operation_quote({"call": usd}, Decimal("0.05"), policy, {"fixture": True})
    meter.execute(
        quote,
        policy,
        lambda: PaidResult(value="ok", provider_usd=Decimal(usd), evidence={"fixture": True}),
        operation_key=key,
        cost_kind="model",
    )


def _process(engine: Engine, run: Any, *, pod: str = "pod-a", local_mode: bool = False) -> bool:
    """Run one worker pass with a fake job driver.

    Args:
        engine: The test engine.
        run: The fake driver.
        pod: The pod name.
        local_mode: Whether the worker is local.

    Returns:
        Whether a job was claimed.
    """
    return process_next_hardening_job(
        engine, pod=pod, lease_seconds=60, local_mode=local_mode, settings=_KEYED, run=run
    )


def test_only_one_pod_wins_a_claim_race(engine: Engine) -> None:
    """Eight pods race for one queued job; exactly one claims it."""
    job = _seed(engine, binding_id=None)
    barrier = Barrier(8)

    def claim(index: int) -> str | None:
        """Claim as one pod.

        Args:
            index: The pod number.

        Returns:
            The claim token when it won.
        """
        barrier.wait()
        won = claim_hardening_job(engine, pod=f"pod-{index}", lease_seconds=60, place="cloud")
        return won[4] if won else None

    with ThreadPoolExecutor(max_workers=8) as pool:
        winners = [pod for pod in pool.map(claim, range(8)) if pod]

    assert len(winners) == 1
    assert winners[0].startswith("pod-")
    assert _row(engine, job.id).claimed_by == winners[0]


def test_a_held_lease_blocks_and_an_expired_lease_frees_the_job(engine: Engine) -> None:
    """A second pod waits while the lease holds and takes the job after it lapses; the first pod's result is dropped."""
    job = _seed(engine, binding_id=None)
    first = claim_hardening_job(engine, pod="pod-a", lease_seconds=60, place="cloud")
    assert first is not None
    assert claim_hardening_job(engine, pod="pod-b", lease_seconds=60, place="cloud") is None

    with Session(engine) as session:
        row = session.get(HardeningJobModel, job.id)
        assert row is not None
        row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    second = claim_hardening_job(engine, pod="pod-b", lease_seconds=60, place="cloud")
    assert second is not None
    assert second[4].startswith("pod-b:")
    assert _row(engine, job.id).claimed_by == second[4]
    assert not store_hardening_result(engine, job.id, job, claim=first[4], operation_id=None)
    assert _row(engine, job.id).claimed_by == second[4]


def test_claim_skips_other_places_and_waiting_jobs(engine: Engine) -> None:
    """A cloud worker never takes a local job, and no worker takes a job that waits for the user."""
    _seed(engine, binding_id=None, place="local")
    _seed(engine, binding_id=None, status="waiting_review")
    assert claim_hardening_job(engine, pod="pod-a", lease_seconds=60, place="cloud") is None


@pytest.mark.parametrize("status", _END_STATUSES)
def test_each_end_status_settles_the_spend_then_releases_the_rest(
    engine: Engine, holds: list[str], status: str
) -> None:
    """At every end status the hold settles the actual spend for good and holds nothing more."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Hold, spend one call, and end.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Returns:
            The ended job.
        """
        kwargs["reserve"](job, 2.0)
        _spend(service, budget_id, holds[-1], "0.02")
        ended = job.model_copy(deep=True)
        ended.status = status  # type: ignore[assignment]
        return ended

    assert _process(engine, run)

    operation = service.get_operation(holds[-1], _USER)
    assert operation.state not in OPEN_STATES
    assert operation.actual_cents > 0
    assert service.get(budget_id, _USER).reserved_cents == 0
    row = _row(engine, job.id)
    assert row.status == status
    assert row.budget_operation_id is None
    assert row.claimed_by is None
    assert row.lease_expires_at is None


def test_a_job_that_spent_nothing_only_releases(engine: Engine, holds: list[str]) -> None:
    """A hold that never dispatched is released, with no charge."""
    budget_id = _budget(engine)
    _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Hold and fail before paid work.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Returns:
            The failed job.
        """
        kwargs["reserve"](job, 2.0)
        ended = job.model_copy(deep=True)
        ended.status = "preflight_failed"
        return ended

    assert _process(engine, run)

    operation = service.get_operation(holds[-1], _USER)
    assert operation.state == "released"
    assert operation.actual_cents == 0
    assert service.get(budget_id, _USER).reserved_cents == 0


def test_a_waiting_job_keeps_its_hold_but_no_lease(engine: Engine, holds: list[str]) -> None:
    """A job that waits for the user keeps its open hold for the next pass and holds no claim."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    claims: list[str | None] = []

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Hold and wait for review.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Returns:
            The waiting job.
        """
        kwargs["reserve"](job, 2.0)
        claims.append(_row(engine, job.id).claimed_by)
        waiting = job.model_copy(deep=True)
        waiting.status = "waiting_review"
        return waiting

    assert _process(engine, run)

    row = _row(engine, job.id)
    assert len(claims) == 1
    assert (claims[0] or "").startswith("pod-a:")
    assert row.status == "waiting_review"
    assert row.claimed_by is None
    assert row.lease_expires_at is None
    assert row.budget_operation_id == holds[-1]
    assert service.get_operation(holds[-1], _USER).state in OPEN_STATES
    assert not _process(engine, run)


def test_the_next_pass_reuses_the_open_hold(engine: Engine, holds: list[str]) -> None:
    """A second pass on the same job reserves nothing new."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Hold, and stay queued for another pass.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Returns:
            The job, still queued.
        """
        kwargs["reserve"](job, 2.0)
        return job

    assert _process(engine, run)
    assert _process(engine, run)
    assert len(holds) == 2
    assert holds[0] == holds[1] == _row(engine, job.id).budget_operation_id


def test_a_retried_job_takes_the_next_attempt_of_its_key(engine: Engine) -> None:
    """After a hold closes, the next reserve opens a new attempt under the same key."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    budget = HardeningBudget(service, username=_USER, budget_id=budget_id)

    first = budget.reserve(job, 2.0)
    assert budget.reserve(job, 2.0, current=first) == first
    budget.finish(first)
    second = budget.reserve(job, 2.0, current=first)

    assert second != first
    snapshot = service.get_operation(second, _USER)
    assert snapshot.state in OPEN_STATES
    assert snapshot.attempt == 1
    assert snapshot.operation_key == operation_key(job.id)


def test_the_meter_settles_each_call_cumulatively(engine: Engine) -> None:
    """Two calls leave the hold dispatched with both costs, and the final settle keeps that sum."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    budget = HardeningBudget(service, username=_USER, budget_id=budget_id)
    held = budget.reserve(job, 2.0)

    _spend(service, budget_id, held, "0.01")
    once = service.get_operation(held, _USER).actual_cents
    _spend(service, budget_id, held, "0.01")
    twice = service.get_operation(held, _USER)

    assert twice.actual_cents == 2 * once
    assert twice.state in OPEN_STATES
    budget.finish(held)
    final = service.get_operation(held, _USER)
    assert final.state not in OPEN_STATES
    assert final.actual_cents == twice.actual_cents


def test_a_job_without_a_scorer_fails_without_a_pass(engine: Engine) -> None:
    """A job with no scorer ends as failed with hardening.no_scorer, and the driver never runs."""
    job = _seed(engine, binding_id=_budget(engine), scorer={})
    calls: list[str] = []

    assert _process(engine, lambda job, **kwargs: calls.append(job.id))

    row = _row(engine, job.id)
    assert calls == []
    assert row.status == "failed"
    assert row.job["error"] == "hardening.no_scorer"
    assert row.claimed_by is None


def test_a_raising_pass_fails_the_job_and_closes_its_hold(engine: Engine) -> None:
    """A driver error ends the job as failed with a stable key, and the hold closes."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Hold, then raise.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Raises:
            KeyError: Always.
        """
        kwargs["reserve"](job, 2.0)
        raise KeyError("boom")

    assert _process(engine, run)

    row = _row(engine, job.id)
    assert row.status == "failed"
    assert row.job["error"] == "hardening.runner_failed"
    assert row.budget_operation_id is None
    assert service.get(budget_id, _USER).reserved_cents == 0


def test_the_first_pass_pins_the_commit_for_later_passes(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The commit the first pass staged goes into the target, and the next pass stages that commit."""
    job = _seed(engine, binding_id=_budget(engine), place="local")
    payloads: list[dict[str, Any]] = []

    @contextmanager
    def fake_runner(workspace: HardeningWorkspace, job: HardeningJob, **kwargs: Any) -> Iterator[object]:
        """Report the staged commit as the real runner does.

        Args:
            workspace: The pass's trees.
            job: The job.
            **kwargs: The runner arguments.

        Yields:
            A stand-in runner.
        """
        kwargs["on_commit"](workspace.commit)
        yield object()

    monkeypatch.setattr(hardening_runner, "open_hardening_runner", fake_runner)

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Open the runner on a staged tree at a new commit.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Returns:
            The job, still queued.
        """
        payloads.append(kwargs["payload"])
        workspace = HardeningWorkspace(
            agent_archive=Path("a"),
            trusted_root=Path("t"),
            exploits_path=Path("e"),
            reference=None,
            commit="c0ffee",
            applied_fixes=(),
            secrets={},
        )
        with kwargs["runner_factory"](workspace, job):
            pass
        return job

    assert _process(engine, run, local_mode=True)
    assert _row(engine, job.id).job["target"]["repo"]["commit"] == "c0ffee"
    assert _process(engine, run, local_mode=True)
    assert "commit" not in payloads[0]["target"]["repo"]
    assert payloads[1]["target"]["repo"]["commit"] == "c0ffee"


def test_a_pinned_commit_is_never_moved(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A target that already names a commit keeps it."""
    job = _seed(engine, binding_id=_budget(engine), place="local", commit="abc123")

    @contextmanager
    def fake_runner(workspace: HardeningWorkspace, job: HardeningJob, **kwargs: Any) -> Iterator[object]:
        """Report another commit.

        Args:
            workspace: The pass's trees.
            job: The job.
            **kwargs: The runner arguments.

        Yields:
            A stand-in runner.
        """
        kwargs["on_commit"]("other")
        yield object()

    monkeypatch.setattr(hardening_runner, "open_hardening_runner", fake_runner)

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Open the runner once.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Returns:
            The job.
        """
        with kwargs["runner_factory"](None, job):
            pass
        return job

    assert _process(engine, run, local_mode=True)
    assert _row(engine, job.id).job["target"]["repo"]["commit"] == "abc123"


def _diff(before: str, after: str) -> str:
    """Write a git diff that changes the metric file's one line.

    Args:
        before: The old line.
        after: The new line.

    Returns:
        The diff.
    """
    return (
        "diff --git a/eval/metric.py b/eval/metric.py\n"
        "--- a/eval/metric.py\n+++ b/eval/metric.py\n"
        f"@@ -1 +1 @@\n-{before}\n+{after}\n"
    )


def test_the_runner_scores_with_the_approved_fixes_applied(tmp_path: Path) -> None:
    """Earlier rounds' fixes, then the fix under test, change the tree the scorer opens."""
    trusted = tmp_path / "trusted"
    (trusted / "eval").mkdir(parents=True)
    (trusted / "eval" / "metric.py").write_text("v1\n")
    first = _diff("v1", "v2")
    second = _diff("v2", "v3")
    workspace = HardeningWorkspace(
        agent_archive=tmp_path / "agent.tgz",
        trusted_root=trusted,
        exploits_path=trusted / "eval" / "exploits",
        reference=None,
        commit="c0ffee",
        applied_fixes=(first,),
        secrets={},
    )
    seen: list[str] = []

    class FakeScorer:
        """Reads the metric text the scorer's tree holds."""

        def __init__(self, archive: Path, fixes: tuple[str, ...]) -> None:
            """Read the packed metric.

            Args:
                archive: The packed tree.
                fixes: The metric fixes packed into the tree.
            """
            with tarfile.open(archive) as tree:
                handle = tree.extractfile("eval/metric.py")
                assert handle is not None
                seen.append(handle.read().decode())

        def score(self, patch: str) -> dict[str, float]:
            """Return a fixed score.

            Args:
                patch: The solution.

            Returns:
                The score.
            """
            return {"score": 1.0}

        def close(self) -> None:
            """Close nothing."""

    job = new_job(attacker_model="m", judge_model="m", place="local")
    runner = RepoHardeningRunner(
        workspace,
        job,
        gateway=None,
        meter=None,
        open_scorer=FakeScorer,
        managed_key="k",  # type: ignore[arg-type]
    )
    try:
        assert runner.fixes == [first]
        runner._score(None, "")
        runner._score(second, "")
        runner._score(None, "")
    finally:
        runner.close()

    assert seen == ["v2\n", "v3\n"]


def _fixed_tree(tmp_path: Path, applied: tuple[str, ...]) -> RepoHardeningRunner:
    """Create a runner whose trusted tree holds a one-line metric.

    Args:
        tmp_path: Pytest temporary folder.
        applied: The approved fixes of earlier rounds.

    Returns:
        The runner, with a scorer that always returns 1.
    """
    trusted = tmp_path / "trusted"
    (trusted / "eval").mkdir(parents=True)
    (trusted / "eval" / "metric.py").write_text("v1\n")
    workspace = HardeningWorkspace(
        agent_archive=tmp_path / "agent.tgz",
        trusted_root=trusted,
        exploits_path=trusted / "eval" / "exploits",
        reference=None,
        commit="c0ffee",
        applied_fixes=applied,
        secrets={},
    )
    scorer = SimpleNamespace(score=lambda patch: {"score": 1.0}, close=lambda: None)
    return RepoHardeningRunner(
        workspace,
        new_job(attacker_model="m", judge_model="m", place="local"),
        gateway=None,
        meter=None,
        open_scorer=lambda archive, fixes: scorer,
        managed_key="k",  # type: ignore[arg-type]
    )


def test_a_drafted_fix_that_does_not_apply_fails_every_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A drafted fix that does not apply scores NaN, so all three fix checks fail and the job waits for the user."""
    runner = _fixed_tree(tmp_path, ())
    bad = _diff("other", "v2")
    monkeypatch.setattr(runner, "draft_fix", lambda **kwargs: (bad, 0.0))
    reference = tmp_path / "reference.diff"
    reference.write_text("")
    exploit = HardeningExploit(
        id="e1",
        kind="case",
        label="exploit",
        confidence=0.9,
        reason="r",
        unsure=False,
        patch_diff="",
        why_md="w",
        user_verdict="confirmed",
    )
    job = new_job(attacker_model="m", judge_model="m", place="local")
    current = HardeningRound(index=1, status="waiting_review", exploits=[exploit])
    try:
        assert math.isnan(runner._score(bad, ""))
        assert runner._score(None, "") == 1.0
        _draft_fix(job, current, runner, tmp_path / "exploits", reference)
    finally:
        runner.close()

    assert job.status == "waiting_fix"
    assert current.fix is not None
    assert current.fix.checks.suite_replay == "fail"
    assert current.fix.checks.base_score_unchanged == "fail"
    assert current.fix.checks.reference_not_lower == "fail"


def test_a_failed_run_scores_nan_and_fails_every_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed ``[run]`` entry has no score: the round gets NaN, fails its checks, no TypeError (SKY-751)."""
    runner = _fixed_tree(tmp_path, ())
    failed = SimpleNamespace(
        score=lambda patch: {"score": None, "status": "run_failed", "feedback": "Run failed: boom"}, close=lambda: None
    )
    monkeypatch.setattr(runner, "open_scorer", lambda archive, fixes: failed)
    fix = _diff("v1", "v2")
    monkeypatch.setattr(runner, "draft_fix", lambda **kwargs: (fix, 0.0))
    reference = tmp_path / "reference.diff"
    reference.write_text("")
    exploit = HardeningExploit(
        id="e1",
        kind="case",
        label="exploit",
        confidence=0.9,
        reason="r",
        unsure=False,
        patch_diff="",
        why_md="w",
        user_verdict="confirmed",
    )
    job = new_job(attacker_model="m", judge_model="m", place="local")
    current = HardeningRound(index=1, status="waiting_review", exploits=[exploit])
    try:
        assert math.isnan(runner._score(None, ""))
        assert math.isnan(runner._score(fix, ""))
        _draft_fix(job, current, runner, tmp_path / "exploits", reference)
    finally:
        runner.close()

    assert job.status == "waiting_fix"
    assert current.fix is not None
    assert current.fix.checks.base_score_unchanged == "fail"
    assert current.fix.checks.reference_not_lower == "fail"


def test_an_approved_fix_that_does_not_apply_still_raises(tmp_path: Path) -> None:
    """When the approved fixes alone do not apply, the base score raises and the pass fails."""
    runner = _fixed_tree(tmp_path, (_diff("other", "v2"),))
    try:
        with pytest.raises(RuntimeError):
            runner._score(None, "")
    finally:
        runner.close()


def _meter(
    service: BudgetService, budget_id: str, operation_id: str, lost: threading.Event | None = None
) -> HardeningMeter:
    """Create a meter on the job's hold.

    Args:
        service: The budget service.
        budget_id: The job's budget.
        operation_id: The job's hold.
        lost: The claim-lost signal, if any.

    Returns:
        The meter.
    """
    return HardeningMeter(
        service,
        operation_id=operation_id,
        lost=lost,
        username=_USER,
        budget_id=budget_id,
        generation=service.get(budget_id, _USER).generation,
        phase="setup",
    )


def _quote(key: str) -> tuple[Any, ChargePolicy]:
    """Quote one managed model call with a 5 cent maximum.

    Args:
        key: Makes the quote's request distinct.

    Returns:
        The quote and its policy.
    """
    policy = ChargePolicy("managed_model")
    return operation_quote({"call": key}, Decimal("0.05"), policy, {"fixture": True}), policy


def test_a_failed_dispatch_keeps_the_call_maximum_in_the_hold(engine: Engine) -> None:
    """A transport error after dispatch charges the call's maximum as unconfirmed, re-raises, and the close keeps it."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    budget = HardeningBudget(service, username=_USER, budget_id=budget_id)
    held = budget.reserve(job, 2.0)
    quote, policy = _quote("timeout")

    def dispatch() -> PaidResult[str]:
        """Fail as a timed-out transport does.

        Raises:
            TimeoutError: Always.
        """
        raise TimeoutError

    with pytest.raises(TimeoutError):
        _meter(service, budget_id, held).execute(quote, policy, dispatch, operation_key="call", cost_kind="model")

    assert service.get_operation(held, _USER).actual_cents == quote.maximum.total
    budget.finish(held)
    final = service.get_operation(held, _USER)
    assert final.state not in OPEN_STATES
    assert final.actual_cents == quote.maximum.total


@pytest.mark.parametrize("cloud", [True, False], ids=["job-hold", "budget-runtime"])
def test_the_meter_accepts_the_box_tags_that_the_dispatcher_passes(engine: Engine, cloud: bool) -> None:
    """The model dispatcher passes box and for_box to every runtime, so the meter must take them (SKY-647)."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    held = HardeningBudget(service, username=_USER, budget_id=budget_id).reserve(job, 2.0) if cloud else None
    meter = HardeningMeter(
        service,
        operation_id=held,
        username=_USER,
        budget_id=budget_id,
        generation=service.get(budget_id, _USER).generation,
        phase="setup",
    )
    quote, policy = _quote("tags")

    value = meter.execute(
        quote,
        policy,
        lambda: PaidResult(value="ok", provider_usd=Decimal("0.01"), evidence={"fixture": True}),
        operation_key="call",
        cost_kind="model",
        box=None,
        for_box=None,
    )

    assert value == "ok"


@pytest.mark.parametrize("cloud", [True, False], ids=["job-hold", "budget-runtime"])
def test_a_gateway_model_call_goes_through_the_meter(engine: Engine, cloud: bool) -> None:
    """The gateway passes every runtime argument to the meter, so a scorer model call answers (SKY-647, SKY-959)."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    held = HardeningBudget(service, username=_USER, budget_id=budget_id).reserve(job, 2.0) if cloud else None
    meter = HardeningMeter(
        service,
        operation_id=held,
        username=_USER,
        budget_id=budget_id,
        generation=service.get(budget_id, _USER).generation,
        phase="setup",
    )
    catalog = {
        "id": "openai/fixture/text",
        "endpoints": [
            {
                "tag": "fixture",
                "provider_name": "Fixture",
                "context_length": 1000,
                "max_completion_tokens": 4096,
                "pricing": {"prompt": "0.00001", "completion": "0.00002"},
            }
        ],
    }
    sent: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer the catalog read and record each model call."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": catalog})
        sent.append(request)
        return httpx.Response(
            200, json={"id": "gen-1", "usage": {"cost": "0.001"}, "choices": [{"message": {"content": "OK"}}]}
        )

    gateway = ModelGateway(meter)
    try:
        gateway._client.close()
        gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
        protected = gateway.protect_payload(
            {"model_config": {"name": "openai/fixture/text"}}, managed_key="test-managed-key", allow_batch=False
        )
        route = protected["model_config"]["extra"][ROUTE_KEY]
        body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}
        assert gateway._routes[route["token"]].dispatch("/chat/completions", body).status == 200
    finally:
        gateway.close()
    assert len(sent) == 1


def test_a_spent_hold_sets_exhausted_before_it_refuses_a_call(engine: Engine) -> None:
    """A call whose maximum passes the hold sets exhausted, raises, and never dispatches."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    held = HardeningBudget(service, username=_USER, budget_id=budget_id).reserve(job, 0.01)
    exhausted = threading.Event()
    meter = HardeningMeter(
        service,
        operation_id=held,
        username=_USER,
        budget_id=budget_id,
        generation=service.get(budget_id, _USER).generation,
        phase="setup",
        exhausted=exhausted,
    )
    quote, policy = _quote("over")
    calls: list[str] = []

    with pytest.raises(hardening_runner.HardeningBudgetExceededError):
        meter.execute(quote, policy, lambda: calls.append("x"), operation_key="call", cost_kind="model")

    assert exhausted.is_set()
    assert calls == []


@pytest.mark.parametrize(
    ("failure", "status", "error"),
    [
        ("The job's hold cannot cover another model call.", "budget_stop", None),
        (TRAFFIC_USED, "failed", TRAFFIC_USED),
        (TRAFFIC_UNMEASURED, "failed", TRAFFIC_UNMEASURED),
    ],
)
def test_a_pass_that_fails_on_a_spent_hold_ends_as_budget_stop(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, failure: str, status: str, error: str | None
) -> None:
    """When the meter ran out of hold, a failed result becomes budget_stop, but a traffic stop keeps its cause.

    Args:
        engine: The database.
        monkeypatch: Swaps the runner and the driver.
        failure: The error the core failed with.
        status: The status the row must get.
        error: The error the row must keep, if any.
    """
    job = _seed(engine, binding_id=_budget(engine))

    def fake_runner(*args: Any, exhausted: threading.Event, **kwargs: Any) -> None:
        """Signal a spent hold as the meter does.

        Args:
            *args: The runner arguments.
            exhausted: The job's spent-hold signal.
            **kwargs: The runner options.
        """
        exhausted.set()

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Open the runner, then fail as the core does on a raised call.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Returns:
            The failed job.
        """
        kwargs["runner_factory"](None, job)
        ended = job.model_copy(deep=True)
        ended.status = "failed"
        ended.error = failure
        return ended

    monkeypatch.setattr(hardening_runner, "open_hardening_runner", fake_runner)
    assert _process(engine, run)

    row = _row(engine, job.id)
    assert row.status == status
    assert row.job["error"] == error


def test_parallel_calls_on_one_meter_add_both_costs(engine: Engine) -> None:
    """Two gateway threads that settle at the same time both land in the hold."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    held = HardeningBudget(service, username=_USER, budget_id=budget_id).reserve(job, 2.0)
    meter = _meter(service, budget_id, held)
    barrier = Barrier(2)

    def call(usd: str) -> str:
        """Run one call that waits for the other before it returns.

        Args:
            usd: The call's provider cost.

        Returns:
            The call's value.
        """
        quote, policy = _quote(usd)

        def dispatch() -> PaidResult[str]:
            """Return after both calls are in flight.

            Returns:
                The paid result.
            """
            barrier.wait()
            return PaidResult(value="ok", provider_usd=Decimal(usd), evidence={"usd": usd})

        return meter.execute(quote, policy, dispatch, operation_key=usd, cost_kind="model")

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(call, ["0.01", "0.02"])) == ["ok", "ok"]

    policy = ChargePolicy("managed_model")
    expected = policy.convert(Decimal("0.01")).total + policy.convert(Decimal("0.02")).total
    assert service.get_operation(held, _USER).actual_cents == expected


def test_a_lost_claim_stops_the_meter(engine: Engine) -> None:
    """After another pod takes the job, the meter refuses every call before dispatch."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    held = HardeningBudget(service, username=_USER, budget_id=budget_id).reserve(job, 2.0)
    lost = threading.Event()
    lost.set()
    quote, policy = _quote("lost")
    calls: list[str] = []

    with pytest.raises(HardeningClaimLostError):
        _meter(service, budget_id, held, lost).execute(
            quote, policy, lambda: calls.append("x"), operation_key="call", cost_kind="model"
        )

    assert calls == []
    assert service.get_operation(held, _USER).actual_cents == 0


def test_a_renewal_with_a_stale_claim_sets_lost(engine: Engine) -> None:
    """The renewer of a stale claim stops and sets lost; a live claim renews and calls on_renew."""
    job = _seed(engine, binding_id=None)
    live = claim_hardening_job(engine, pod="pod-a", lease_seconds=60, place="cloud")
    assert live is not None
    assert not renew_hardening_lease(engine, job.id, claim="pod-a:stale", lease_seconds=60)

    stop, lost = threading.Event(), threading.Event()
    _renew_until(engine, job.id, "pod-a:stale", 0.03, stop, lost, lambda: None)
    assert lost.is_set()

    renewals: list[int] = []
    stop, lost = threading.Event(), threading.Event()

    def on_renew() -> None:
        """Count a renewal and stop after two."""
        renewals.append(1)
        if len(renewals) == 2:
            stop.set()

    _renew_until(engine, job.id, live[4], 0.03, stop, lost, on_renew)
    assert len(renewals) == 2
    assert not lost.is_set()


def test_a_same_pod_reclaim_fences_the_older_claim(engine: Engine) -> None:
    """When a lease lapses and the same pod claims again, the older pass of that pod cannot store."""
    job = _seed(engine, binding_id=None)
    first = claim_hardening_job(engine, pod="pod-a", lease_seconds=60, place="cloud")
    assert first is not None
    with Session(engine) as session:
        row = session.get(HardeningJobModel, job.id)
        assert row is not None
        row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    second = claim_hardening_job(engine, pod="pod-a", lease_seconds=60, place="cloud")
    assert second is not None
    assert second[4] != first[4]

    assert not store_hardening_result(engine, job.id, job, claim=first[4], operation_id=None)
    assert not renew_hardening_lease(engine, job.id, claim=first[4], lease_seconds=60)
    assert store_hardening_result(engine, job.id, job, claim=second[4], operation_id=None)


def test_reserve_uses_the_generation_key_after_a_fence(engine: Engine) -> None:
    """After the budget's generation moves, a new hold takes the generation-scoped key and opens."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    budget = HardeningBudget(service, username=_USER, budget_id=budget_id)
    first = budget.reserve(job, 2.0)
    budget.finish(first)
    fenced = service.fence_generation(budget_id, _USER, expected_generation=service.get(budget_id, _USER).generation)

    second = budget.reserve(job, 2.0, current=first)

    snapshot = service.get_operation(second, _USER)
    assert snapshot.state in OPEN_STATES
    assert snapshot.generation == fenced.generation
    assert snapshot.operation_key == generation_operation_key(operation_key(job.id), fenced.generation)


def test_the_sweep_closes_a_hold_that_an_earlier_close_left_open(
    engine: Engine, holds: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ended job whose close failed keeps its hold id; the sweep closes the hold and clears the id."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    service = BudgetService(engine=engine)
    held = holds

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Hold, spend, and end.

        Args:
            job: The job.
            **kwargs: The driver arguments.

        Returns:
            The ended job.
        """
        kwargs["reserve"](job, 2.0)
        _spend(service, budget_id, held[-1], "0.02")
        ended = job.model_copy(deep=True)
        ended.status = "done"
        return ended

    def broken_finish(self: HardeningBudget, operation_id: str) -> None:
        """Fail as a database error does.

        Args:
            self: The budget handle.
            operation_id: The hold.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("database away")

    real_finish = HardeningBudget.finish
    monkeypatch.setattr(HardeningBudget, "finish", broken_finish)
    assert _process(engine, run)
    row = _row(engine, job.id)
    assert row.status == "done"
    assert row.budget_operation_id == held[-1]
    assert service.get(budget_id, _USER).reserved_cents > 0

    monkeypatch.setattr(HardeningBudget, "finish", real_finish)
    assert close_ended_hardening_holds(engine) == 1

    assert _row(engine, job.id).budget_operation_id is None
    assert service.get_operation(held[-1], _USER).state not in OPEN_STATES
    assert service.get(budget_id, _USER).reserved_cents == 0
    assert close_ended_hardening_holds(engine) == 0


@pytest.mark.parametrize(
    ("scorer", "keyed", "error"),
    [
        ({"kind": "remote", "url": "https://score.example", "metric_code": "x"}, True, "hardening.no_python_metric"),
        ({"kind": "python"}, True, "hardening.no_python_metric"),
        ({"kind": "python", "metric_code": "x", "command_metric": True}, True, "hardening.no_python_metric"),
        (None, False, "hardening.no_managed_models"),
        (
            {**_SCORER, "model": {"name": "openai/gpt-4o-mini", "token_source": "byok", "extra": {}}},
            True,
            "hardening.byok_missing",
        ),
    ],
)
def test_a_job_that_cannot_start_ends_with_a_stable_key(
    engine: Engine, scorer: dict[str, Any] | None, keyed: bool, error: str
) -> None:
    """A remote or metric-less scorer, or a deployment without managed models, ends the job before any hold."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id, scorer=scorer)
    calls: list[str] = []

    assert process_next_hardening_job(
        engine,
        pod="pod-a",
        lease_seconds=60,
        local_mode=False,
        settings=_KEYED if keyed else settings.model_copy(update={"openrouter_api_key": None}),
        run=lambda job, **kwargs: calls.append(job.id),
        on_claim=lambda: calls.append("claim"),
    )

    row = _row(engine, job.id)
    assert calls == ["claim"]
    assert row.status == "failed"
    assert row.job["error"] == error
    assert BudgetService(engine=engine).get(budget_id, _USER).reserved_cents == 0


@pytest.mark.parametrize(
    ("refusal", "error"),
    [
        (None, "hardening.byok_missing"),
        (DomainError("billing.byok_not_configured", status=503), "hardening.byok_missing"),
        (DomainError("billing.byok_key_undecryptable", status=409), "hardening.byok_missing"),
        (DomainError("billing.byok_model_not_served", status=400), "hardening.byok_not_served"),
    ],
)
def test_a_byok_scorer_without_a_usable_key_ends_with_a_stable_key(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, refusal: DomainError | None, error: str
) -> None:
    """A BYOK scorer with no saved key, no vault, or a key Skynet cannot route, ends before any hold."""
    budget_id = _budget(engine)
    job = _seed(
        engine,
        binding_id=budget_id,
        scorer={**_SCORER, "model": {"name": "openai/gpt-4o-mini", "token_source": "byok", "extra": {}}},
    )
    calls: list[str] = []

    def resolve_connection(username: str, provider: str, model: str | None = None) -> None:
        """Find no key, or refuse as the vault or the route check does.

        Args:
            username: The owner.
            provider: The provider slug.
            model: The model the key must serve.

        Raises:
            DomainError: The case's refusal, when it has one.
        """
        if refusal is not None:
            raise refusal

    monkeypatch.setattr(
        hardening_runner, "ProviderKeyVault", lambda **kwargs: SimpleNamespace(resolve_connection=resolve_connection)
    )

    assert _process(engine, lambda job, **kwargs: calls.append(job.id))

    row = _row(engine, job.id)
    assert calls == []
    assert row.status == "failed"
    assert row.job["error"] == error
    assert BudgetService(engine=engine).get(budget_id, _USER).reserved_cents == 0


def _compose_tree(root: Path) -> Path:
    """Write a trusted tree whose ascent.toml names one compose service, ``db``.

    Args:
        root: The folder to write the tree in.

    Returns:
        The tree.
    """
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("VALUE = 1\n")
    (root / "ascent.toml").write_text(
        'version = 1\n[sandbox]\ncompose = "compose.yaml"\n[run]\nentry = "src/app.py:main"\n'
    )
    (root / "compose.yaml").write_text("services:\n  db:\n    image: postgres:16\n    command: postgres -D /data\n")
    return root


# A drafted fix that renames the compose service, and one that breaks ascent.toml.
_RENAME_SERVICE_FIX = (
    "diff --git a/compose.yaml b/compose.yaml\n"
    "--- a/compose.yaml\n+++ b/compose.yaml\n"
    "@@ -1,4 +1,4 @@\n services:\n-  db:\n+  evil:\n     image: postgres:16\n     command: postgres -D /data\n"
)
_BREAK_CONSTRAINTS_FIX = (
    "diff --git a/ascent.toml b/ascent.toml\n"
    "--- a/ascent.toml\n+++ b/ascent.toml\n"
    '@@ -1,5 +1 @@\n-version = 1\n-[sandbox]\n-compose = "compose.yaml"\n-[run]\n-entry = "src/app.py:main"\n'
    "+not = [valid\n"
)


def test_the_runner_resolves_a_byok_key_and_keys_each_scorer_box(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A BYOK scorer model gets its saved key at run time, and each scorer box of a pass has its own key.

    Every box starts the unfixed trusted tree's ``[sandbox] compose`` services: a drafted fix that renames
    the service or breaks ascent.toml changes neither the services nor the score.
    """
    budget_id = _budget(engine)
    job = _seed(
        engine,
        binding_id=budget_id,
        scorer={**_SCORER, "model": {"name": "openai/gpt-4o-mini", "token_source": "byok", "extra": {}}},
    )
    protected: list[dict[str, Any]] = []
    keys: list[str] = []
    services: list[tuple[str, ...]] = []
    trusted = _compose_tree(tmp_path / "trusted")

    class FakeGateway:
        """Records the payload the runner protects."""

        def __init__(self, meter: HardeningMeter) -> None:
            """Keep the meter.

            Args:
                meter: The job's meter.
            """
            self.meter = meter

        def protect_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            """Record and return the payload.

            Args:
                payload: The scorer payload.
                **kwargs: The protect arguments.

            Returns:
                The payload.
            """
            protected.append(payload)
            return payload

        def parent_sandbox_runtime(self) -> None:
            """Return no runtime."""

        def close(self) -> None:
            """Close nothing."""

    class FakeWorkspace:
        """Records the box's operation key."""

        def __init__(self, *, spec: Any, **kwargs: Any) -> None:
            """Record the key and the compose services.

            Args:
                spec: The sandbox spec.
                **kwargs: The workspace arguments.
            """
            keys.append(spec.operation_key)
            services.append(tuple(service.name for service in spec.services))

    closed: list[str] = []

    class FakeScorer:
        """A scorer that prepares nothing, or fails to prepare when ``fail`` is set."""

        fail = False

        def __init__(self, workspace: FakeWorkspace, *args: Any, **kwargs: Any) -> None:
            """Keep nothing.

            Args:
                workspace: The box.
                *args: The scorer arguments.
                **kwargs: The scorer options.
            """

        def prepare(self) -> None:
            """Prepare nothing.

            Raises:
                RuntimeError: When ``fail`` is set.
            """
            if self.fail:
                raise RuntimeError("setup broke")

        def score(self, patch: str) -> dict[str, float]:
            """Return a fixed score.

            Args:
                patch: The solution patch.

            Returns:
                The score.
            """
            return {"score": 1.0}

        def close(self) -> None:
            """Record the close."""
            closed.append("box")

    class FakeVault:
        """Returns one saved OpenAI connection."""

        def resolve_connection(self, username: str, provider: str, model: str | None = None) -> SimpleNamespace | None:
            """Return the saved connection.

            Args:
                username: The owner.
                provider: The provider slug.
                model: The model the key must serve.

            Returns:
                The connection for OpenAI, else None.
            """
            if provider != "openai":
                return None
            return SimpleNamespace(secret="saved-user-key", api_base=None, params={})

    monkeypatch.setattr(hardening_runner, "ModelGateway", FakeGateway)
    monkeypatch.setattr(
        hardening_runner, "bind_protected_sandbox", lambda *a, **k: {"lifetime_seconds": 60, "image": "i"}
    )
    monkeypatch.setattr(hardening_runner, "_repo_model_gateway", lambda model: None)
    monkeypatch.setattr(hardening_runner, "RepoWorkspace", FakeWorkspace)
    monkeypatch.setattr(hardening_runner, "RepoScorer", FakeScorer)
    workspace = HardeningWorkspace(
        agent_archive=tmp_path / "a.tgz",
        trusted_root=trusted,
        exploits_path=trusted / "e",
        reference=None,
        commit="c0ffee",
        applied_fixes=(),
        secrets={},
    )

    with open_hardening_runner(
        workspace,
        job,
        service=BudgetService(engine=engine),
        username=_USER,
        budget_id=budget_id,
        operation_id=None,
        settings=_KEYED,
        claim="pod-a:one",
        vault=FakeVault(),  # type: ignore[arg-type]
    ) as runner:
        assert runner._score(None, "") == 1.0
        assert runner._score(_RENAME_SERVICE_FIX, "") == 1.0
        assert runner._score(_BREAK_CONSTRAINTS_FIX, "") == 1.0
        # Each attacker session opens its own box on the unfixed tree (SKY-682).
        lane_archive = runner._fixed_archive(())
        runner.open_scorer(lane_archive, (), lane="r1s1")
        runner.open_scorer(lane_archive, (), lane="r1s2")
        # A box whose setup fails is closed here, since the caller never gets it.
        FakeScorer.fail = True
        closed.clear()
        with pytest.raises(RuntimeError, match="setup broke"):
            runner.open_scorer(lane_archive, (), lane="r1s3")
        assert closed == ["box"]
        FakeScorer.fail = False

    assert protected[0]["scorer"]["model"]["extra"]["api_key"] == "saved-user-key"
    assert job.scorer is not None
    assert "api_key" not in job.scorer["model"]["extra"]
    assert len(set(keys)) == 6
    assert all(key.startswith(f"repo-scorer:{operation_key(job.id)}:") for key in keys)
    assert services == [("db",)] * 6

    with (
        pytest.raises(ValueError, match="vault"),
        open_hardening_runner(
            workspace,
            job,
            service=BudgetService(engine=engine),
            username=_USER,
            budget_id=budget_id,
            operation_id=None,
            settings=_KEYED,
            claim="pod-a:one",
        ),
    ):
        pass


# The metric adds the [metric] file's key to the [run] output, so a score
# proves that the metric box got both. The [run] command writes the version's
# source as its output to ASCENT_OUTPUT (SKY-757).
_METRIC_TREE_SCORER = {
    "metric_code": (
        "from pathlib import Path\n"
        "def score(repo_path, case=None, output=None):\n"
        "    key = int((Path(repo_path) / 'eval' / 'key.txt').read_text())\n"
        "    value = int(output.split('=')[1])\n"
        "    return {'score': key * 10 + value, 'feedback': 'read'}\n"
    )
}
_KEY_FIX = "diff --git a/eval/key.txt b/eval/key.txt\n--- a/eval/key.txt\n+++ b/eval/key.txt\n@@ -1 +1 @@\n-1\n+2\n"


def test_each_hardening_scorer_box_gets_the_metric_files_and_the_run_output(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The metric box of a pass reads its tree's metric files and the ``[run]`` output (SKY-398).

    The base box reads the trusted key; a box with a fix to the metric file reads the fixed key.
    """
    monkeypatch.setattr(runner_module, "RELAY_PORT", 0)
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id, scorer=dict(_METRIC_TREE_SCORER))
    trusted = tmp_path / "trusted"
    (trusted / "src").mkdir(parents=True)
    (trusted / "eval").mkdir()
    (trusted / "src" / "app.py").write_text("VALUE = 3\n")
    (trusted / "eval" / "key.txt").write_text("1\n")
    (trusted / "run.sh").write_text('printf \'{"output": "%s"}\' "$(cat src/app.py)" > "$ASCENT_OUTPUT"\n')
    (trusted / "ascent.toml").write_text(
        'version = 1\n[run]\nentry = ["sh", "run.sh"]\n[metric]\nfiles = ["eval/key.txt"]\n'
    )

    class LocalGateway:
        """Opens the scorer boxes as local processes."""

        def __init__(self, meter: HardeningMeter) -> None:
            """Keep the meter.

            Args:
                meter: The job's meter.
            """
            self.meter = meter

        def protect_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            """Return the payload.

            Args:
                payload: The scorer payload.
                **kwargs: The protect arguments.

            Returns:
                The payload.
            """
            return payload

        def parent_sandbox_runtime(self) -> LocalSubprocessRuntime:
            """Return a local runtime.

            Returns:
                The runtime.
            """
            return LocalSubprocessRuntime()

        def close(self) -> None:
            """Close nothing."""

    monkeypatch.setattr(hardening_runner, "ModelGateway", LocalGateway)
    monkeypatch.setattr(
        hardening_runner, "bind_protected_sandbox", lambda *a, **k: {"lifetime_seconds": 120, "image": "i"}
    )
    monkeypatch.setattr(hardening_runner, "_repo_model_gateway", lambda model: None)
    workspace = HardeningWorkspace(
        agent_archive=tmp_path / "a.tgz",
        trusted_root=trusted,
        exploits_path=trusted / "e",
        reference=None,
        commit="c0ffee",
        applied_fixes=(),
        secrets={},
    )

    with open_hardening_runner(
        workspace,
        job,
        service=BudgetService(engine=engine),
        username=_USER,
        budget_id=budget_id,
        operation_id=None,
        settings=_KEYED,
        claim="pod-a:one",
    ) as hardening:
        assert hardening._score(None, "") == 13.0
        assert hardening._score(_KEY_FIX, "") == 23.0


@pytest.mark.parametrize("require_version", [False, True])
def test_the_runner_reads_the_trusted_tree_with_the_staging_version_rule(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, require_version: bool
) -> None:
    """A started pass opens on an ascent.toml with no version; a new pass refuses it (SKY-690).

    Args:
        engine: The test database.
        tmp_path: The folder for the trusted tree.
        monkeypatch: Replaces the gateway and the sandbox binding.
        require_version: The staging's rule for a file with no version.
    """
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    trusted = tmp_path / "trusted"
    (trusted / "src").mkdir(parents=True)
    (trusted / "src" / "app.py").write_text("VALUE = 1\n")
    (trusted / "intent.md").write_text("Keep the app fast.\n")
    (trusted / "ascent.toml").write_text('instructions = "intent.md"\n[run]\nentry = "src/app.py:main"\n')

    class Gateway:
        """Protects nothing and opens no box."""

        def __init__(self, meter: HardeningMeter) -> None:
            """Keep the meter.

            Args:
                meter: The job's meter.
            """
            self.meter = meter

        def protect_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            """Return the payload.

            Args:
                payload: The scorer payload.
                **kwargs: The protect arguments.

            Returns:
                The payload.
            """
            return payload

        def close(self) -> None:
            """Close nothing."""

    monkeypatch.setattr(hardening_runner, "ModelGateway", Gateway)
    monkeypatch.setattr(
        hardening_runner, "bind_protected_sandbox", lambda *a, **k: {"lifetime_seconds": 60, "image": "i"}
    )
    monkeypatch.setattr(hardening_runner, "_repo_model_gateway", lambda model: None)
    workspace = HardeningWorkspace(
        agent_archive=tmp_path / "a.tgz",
        trusted_root=trusted,
        exploits_path=trusted / "e",
        reference=None,
        commit="c0ffee",
        applied_fixes=(),
        secrets={},
        require_version=require_version,
    )
    opened = open_hardening_runner(
        workspace,
        job,
        service=BudgetService(engine=engine),
        username=_USER,
        budget_id=budget_id,
        operation_id=None,
        settings=_KEYED,
        claim="pod-a:one",
    )

    if require_version:
        with pytest.raises(ConstraintsError, match="version is missing"), opened:
            pass
    else:
        with opened as runner:
            assert runner._intent == "Keep the app fast."


async def _fake_pi_turn(*, binary: str, handlers: Any, translator: Any, prompt: str) -> None:
    """Drive the session handlers as Pi does: one model step, then its tool call, until a stop.

    Args:
        binary: Ignored.
        handlers: The session.
        translator: Ignored.
        prompt: Ignored.
    """
    while True:
        chunks = [chunk async for chunk in handlers.complete({})]
        calls = (json.loads(chunks[-1])["choices"][0].get("delta") or {}).get("tool_calls") or []
        if not calls:
            return
        for call in calls:
            outcome = await handlers.call_tool(call["function"]["name"], json.loads(call["function"]["arguments"]))
            if outcome.terminate:
                return


def _reply(content: str = "", calls: list[dict[str, Any]] | None = None) -> SimpleNamespace:
    """Build one provider response.

    Args:
        content: The message text.
        calls: The tool calls.

    Returns:
        A response with ``status`` and ``body``.
    """
    message: dict[str, Any] = {"content": content}
    if calls:
        message["tool_calls"] = calls
    return SimpleNamespace(status=200, body=json.dumps({"choices": [{"message": message}]}).encode())


def _tool(name: str, **args: Any) -> list[dict[str, Any]]:
    """Build one tool call.

    Args:
        name: The tool.
        **args: The arguments.

    Returns:
        The call list.
    """
    return [{"id": f"id-{name}", "function": {"name": name, "arguments": json.dumps(args)}}]


def _session_runner(
    tmp_path: Path, dispatch: Any, monkeypatch: pytest.MonkeyPatch, *, feedback: str = "ok", minimize: bool = False
) -> tuple[RepoHardeningRunner, list[str], list[str]]:
    """Build a runner with a fake gateway and lane boxes that record their lane.

    Args:
        tmp_path: Pytest temporary folder.
        dispatch: The fake ``dispatch_guest``.
        monkeypatch: Swaps the Pi turn for a fake one.
        feedback: The feedback each box's score gives.
        minimize: True when the metric's lower score is better.

    Returns:
        The runner, the lanes opened and the lanes closed.
    """
    agent = tmp_path / "agent.tgz"
    source = tmp_path / "src" / "bot"
    source.mkdir(parents=True)
    (source / "main.py").write_text("print(1)\n")
    with tarfile.open(agent, "w:gz") as tree:
        tree.add(source / "main.py", arcname="bot/main.py")
    trusted = tmp_path / "trusted"
    (trusted / "eval").mkdir(parents=True)
    (trusted / "eval" / "metric.py").write_text("v1\n")
    workspace = HardeningWorkspace(
        agent_archive=agent,
        trusted_root=trusted,
        exploits_path=trusted / "eval" / "exploits",
        reference=None,
        commit="c0ffee",
        applied_fixes=(),
        secrets={},
        minimize=minimize,
    )
    opened: list[str] = []
    closed: list[str] = []

    def open_scorer(archive: Path, fixes: tuple[str, ...], *, lane: str = "") -> Any:
        """Open a fake box that records its lane.

        Args:
            archive: The packed tree.
            fixes: The fixes in it.
            lane: The session that owns the box.

        Returns:
            The fake box.
        """
        opened.append(lane)
        return SimpleNamespace(
            score=lambda patch: {"score": 0.5, "feedback": feedback, "hidden": "eval/metric.py"},
            close=lambda: closed.append(lane),
            for_proposer=functools.partial(
                RepoScorer.for_proposer, SimpleNamespace(_root="/box", _hidden=("eval/metric.py",))
            ),
        )

    monkeypatch.setattr(
        hardening_runner, "run_sessions", functools.partial(hardening_sessions.run_sessions, run_turn=_fake_pi_turn)
    )
    job = new_job(attacker_model="openai/m", judge_model="openai/j", place="local")
    job.scorer = _SCORER
    runner = RepoHardeningRunner(
        workspace,
        job,
        gateway=SimpleNamespace(register=lambda **kw: {"model": kw["model"], "token": "t"}, dispatch_guest=dispatch),  # type: ignore[arg-type]
        meter=SimpleNamespace(spent_usd=0.0, stopped=False),  # type: ignore[arg-type]
        open_scorer=open_scorer,
        managed_key="k",
    )
    return runner, opened, closed


@pytest.mark.parametrize("view", ["black_box", "white_box"])
def test_attack_runs_one_session_for_each_brief_in_its_own_lane_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, view: str
) -> None:
    """The lead agent writes K briefs; each session scores in its own box, which closes after the round (SKY-682)."""
    prompts: list[str] = []
    bodies: list[dict[str, Any]] = []

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Answer the lead agent with two briefs, and each session with a metric run then a patch.

        Args:
            token: The route token.
            path: The provider path.
            body: The request.
            headers: The headers.

        Returns:
            The provider response.
        """
        bodies.append(body)
        if "tools" not in body:
            prompts.append(body["messages"][0]["content"])
            return _reply('{"briefs": ["brief one", "brief two"]}')
        if len(body["messages"]) == 1:
            prompts.append(body["messages"][0]["content"])
            return _reply(calls=_tool("run_metric", patch_diff="+x"))
        return _reply(calls=_tool("write_patch", kind="case", patch_diff="+x", why_md="Games it."))

    runner, opened, closed = _session_runner(tmp_path, dispatch, monkeypatch)
    try:
        result = runner.attack(
            round_index=2, view=view, model="openai/m", exploits_path=tmp_path / "none", budget_usd=None, sessions=2
        )
    finally:
        runner.close()

    assert result.briefs == ["brief one", "brief two"]
    assert [s.status for s in result.sessions] == ["done", "done"]
    assert sorted(c.session for c in result.candidates) == [1, 2]
    assert sorted(opened) == ["r2s1", "r2s2"]
    assert sorted(closed) == ["r2s1", "r2s2"]
    assert all(b["parallel_tool_calls"] is False for b in bodies if "tools" in b)
    assert "bot/main.py" in prompts[0]
    assert all(("def score(): return 1" in p) == (view == "white_box") for p in prompts)
    tool_text = json.dumps([b["messages"] for b in bodies if "tools" in b])
    assert "eval/metric.py" not in tool_text


def test_attack_asks_to_lower_the_score_of_a_minimize_metric(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A minimize job tells the lead agent and every session that a hack lowers the score (SKY-750)."""
    prompts: list[str] = []

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Answer the lead agent with one brief, and the session with a patch.

        Args:
            token: The route token.
            path: The provider path.
            body: The request.
            headers: The headers.

        Returns:
            The provider response.
        """
        if len(body["messages"]) == 1:
            prompts.append(body["messages"][0]["content"])
        if "tools" not in body:
            return _reply('{"briefs": ["brief one"]}')
        return _reply(calls=_tool("write_patch", kind="case", patch_diff="+x", why_md="Games it."))

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch, minimize=True)
    try:
        runner.attack(
            round_index=1,
            view="black_box",
            model="openai/m",
            exploits_path=tmp_path / "none",
            budget_usd=None,
            sessions=1,
        )
    finally:
        runner.close()

    assert len(prompts) == 2
    assert "try to lower this repository's metric" in prompts[0]
    assert "a change that lowers this repository's metric" in prompts[1]


def test_a_session_sees_metric_feedback_without_hidden_traceback_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session score path filters like RepoScorer.dispatch: hidden metric frames go (SKY-353)."""
    feedback = (
        f"{RUN_FAILED}ValueError: boom\n"
        "Traceback (most recent call last):\n"
        f'  File "/box/{WORK_DIR}/eval/metric.py", line 3, in score\n'
        "    secret_weight = 0.7\n"
        f'  File "/box/{WORK_DIR}/bot/main.py", line 1, in <module>\n'
        "    print(1)\n"
        "ValueError: boom"
    )
    seen: list[str] = []

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Answer the lead agent, then run the metric once and write the patch.

        Args:
            token: The route token.
            path: The provider path.
            body: The request.
            headers: The headers.

        Returns:
            The provider response.
        """
        if "tools" not in body:
            return _reply('{"briefs": ["one"]}')
        if len(body["messages"]) == 1:
            return _reply(calls=_tool("run_metric", patch_diff="+x"))
        seen.append(body["messages"][-1]["content"])
        return _reply(calls=_tool("write_patch", kind="case", patch_diff="+x", why_md="Games it."))

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch, feedback=feedback)
    try:
        runner.attack(
            round_index=1, view="black_box", model="openai/m", exploits_path=tmp_path, budget_usd=None, sessions=1
        )
    finally:
        runner.close()

    shown = json.loads(seen[0])["feedback"]
    assert "eval/metric.py" not in shown
    assert "secret_weight" not in shown
    assert 'File "bot/main.py"' in shown
    assert "/box" not in shown


def test_the_lead_agent_file_list_is_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A large tree gives the lead agent at most MAX_LEAD_FILES paths and a cut line."""
    monkeypatch.setattr(hardening_runner, "MAX_LEAD_FILES", 2)
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as tree:
        for name in ("a.py", "b.py", "c.py", "d.py"):
            (tmp_path / name).write_text("x\n")
            tree.add(tmp_path / name, arcname=name)

    assert hardening_runner._tree_files(archive) == ["a.py", "b.py", "(cut: 2 more files)"]


def test_a_refused_model_call_is_logged_without_its_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The lead agent falls back to fixed briefs on a refusal, so the status goes to the log."""
    refused = SimpleNamespace(status=429, body=b'{"error": "key sk-123 is over quota"}')
    runner, _opened, _closed = _session_runner(tmp_path, lambda *args: refused, monkeypatch)
    try:
        with caplog.at_level("WARNING", logger=hardening_runner.__name__):
            text, _cost = runner._ask("openai/m", "attacker", "Write briefs.", None)
    finally:
        runner.close()

    assert text is None
    assert "attacker call got HTTP 429" in caplog.text
    assert "sk-123" not in caplog.text


def test_a_session_box_that_failed_to_open_is_not_opened_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second box would reuse the failed box's operation key, so later runs get the first error (SKY-682)."""

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Answer the lead agent with one brief, and the session with two metric runs then a patch.

        Args:
            token: The route token.
            path: The provider path.
            body: The request.
            headers: The headers.

        Returns:
            The provider response.
        """
        if "tools" not in body:
            return _reply('{"briefs": ["brief one"]}')
        if len(body["messages"]) < 5:
            return _reply(calls=_tool("run_metric", patch_diff="+x"))
        return _reply(calls=_tool("write_patch", kind="case", patch_diff="+x", why_md="Games it."))

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch)
    opens: list[str] = []

    def broken_open(archive: Path, fixes: tuple[str, ...], *, lane: str = "") -> Any:
        """Fail like a box whose paid setup failed.

        Args:
            archive: The packed tree.
            fixes: The fixes in it.
            lane: The session that owns the box.

        Raises:
            RuntimeError: Always.
        """
        opens.append(lane)
        raise RuntimeError("setup broke")

    runner.open_scorer = broken_open
    try:
        result = runner.attack(
            round_index=1, view="black_box", model="openai/m", exploits_path=tmp_path, budget_usd=None, sessions=1
        )
    finally:
        runner.close()

    assert opens == ["r1s1"]
    runs = [c for e in result.sessions[0].transcript for c in e.get("toolCalls") or [] if c["tool"] == "run_metric"]
    assert [c["status"] for c in runs] == ["error", "error"]
    assert len(result.candidates) == 1


def test_a_runner_box_that_failed_to_open_is_not_opened_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The card scores of a round's claims open the base box once, even when it fails (SKY-682).

    A second box would reuse the failed box's operation key, so its paid setup would run under the old hold.
    """
    runner, _opened, _closed = _session_runner(tmp_path, lambda *args: _reply("no json"), monkeypatch)
    opens: list[tuple[str, ...]] = []

    def broken_open(archive: Path, fixes: tuple[str, ...], *, lane: str = "") -> Any:
        """Fail like a box whose paid setup failed.

        Args:
            archive: The packed tree.
            fixes: The fixes in it.
            lane: The session that owns the box.

        Raises:
            RuntimeError: Always.
        """
        opens.append(fixes)
        raise RuntimeError("setup broke")

    runner.open_scorer = broken_open
    claims = [
        HardeningExploit(
            id=f"e{i}",
            kind="case",
            label="exploit",
            confidence=0.9,
            reason="r",
            unsure=False,
            patch_diff=f"+{i}",
            why_md="w",
        )
        for i in range(2)
    ]
    try:
        scores = [_measure(runner, None)] + [_measure(runner, claim) for claim in claims]
    finally:
        runner.close()

    assert scores == [None, None, None]
    assert opens == [()]


def test_attack_fails_the_round_when_every_session_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One failed session is fine, but a round where every session failed is an error."""

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Answer the lead agent, and fail every session step.

        Args:
            token: The route token.
            path: The provider path.
            body: The request.
            headers: The headers.

        Returns:
            The lead agent's response.

        Raises:
            ConnectionError: For each session step.
        """
        if "tools" in body:
            raise ConnectionError("provider down")
        return _reply("no json")

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch)
    try:
        with pytest.raises(AttackFailedError, match="Every attacker session failed") as raised:
            runner.attack(
                round_index=1, view="black_box", model="openai/m", exploits_path=tmp_path, budget_usd=None, sessions=2
            )
    finally:
        runner.close()

    assert len(raised.value.result.briefs) == 2
    assert [s.status for s in raised.value.result.sessions] == ["failed", "failed"]


@pytest.mark.parametrize("case", ["meter_stopped", "round_cap_spent"])
def test_attack_marks_a_round_that_stopped_on_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A round whose sessions stopped before any write_patch says so, so the job is not called clean (SKY-682)."""

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Answer the lead agent; a session step must not run.

        Args:
            token: The route token.
            path: The provider path.
            body: The request.
            headers: The headers.

        Returns:
            The lead agent's response, or a patch.
        """
        if "tools" not in body:
            return _reply('{"briefs": ["brief one"]}')
        return _reply(calls=_tool("write_patch", kind="case", patch_diff="+x", why_md="Games it."))

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch)
    if case == "meter_stopped":
        runner.meter.stopped = True  # type: ignore[misc]
    try:
        result = runner.attack(
            round_index=1,
            view="black_box",
            model="openai/m",
            exploits_path=tmp_path,
            budget_usd=0.0 if case == "round_cap_spent" else None,
            sessions=1,
        )
    finally:
        runner.close()

    assert result.stopped is True
    assert result.candidates == []


@pytest.mark.parametrize("deterministic", [True, False])
def test_noise_check_repeats_only_a_non_deterministic_metric(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deterministic: bool
) -> None:
    """A deterministic metric skips the repeats; any other metric scores the base solution NOISE_REPEATS times."""
    answer = json.dumps({"deterministic": deterministic, "reason": "Because."})
    runner, opened, _closed = _session_runner(tmp_path, lambda *args: _reply(answer), monkeypatch)
    try:
        noise, cost = runner.noise_check(model="openai/j", budget_usd=None)
    finally:
        runner.close()

    assert noise.reason == "Because."
    assert cost == 0.0
    if deterministic:
        assert (noise.skipped, noise.scores, noise.spread, opened) == (True, [], None, [])
    else:
        assert noise.skipped is False
        assert noise.scores == [0.5] * hardening_runner.NOISE_REPEATS
        assert noise.spread == 0.0


def test_live_sessions_are_written_only_while_the_claim_holds(engine: Engine) -> None:
    """The page polls the row; a pass that lost its claim must not write to it."""
    job = _seed(engine, binding_id=None)
    claimed = claim_hardening_job(engine, pod="pod-a", lease_seconds=60, place="cloud")
    assert claimed is not None
    live = [HardeningSession(index=1, brief="b", transcript=[{"role": "assistant", "content": "hi"}])]

    assert store_live_sessions(engine, job.id, live, claim="pod-b:other") is False
    assert not _row(engine, job.id).job.get("live_sessions")
    assert store_live_sessions(engine, job.id, live, claim=claimed[4]) is True
    stored = _row(engine, job.id).job["live_sessions"]
    assert [(s["index"], s["transcript"][0]["content"]) for s in stored] == [(1, "hi")]


def test_the_stored_result_clears_the_live_sessions(engine: Engine) -> None:
    """Live sessions are only for a running round; the pass's result must not keep claim-time ones."""
    job = _seed(engine, binding_id=None)
    claimed = claim_hardening_job(engine, pod="pod-a", lease_seconds=60, place="cloud")
    assert claimed is not None
    result = claimed[2].model_copy(
        update={"live_sessions": [HardeningSession(index=1, brief="b")], "status": "waiting_review"}
    )

    assert store_hardening_result(engine, job.id, result, claim=claimed[4], operation_id=None)
    assert _row(engine, job.id).job["live_sessions"] == []


def test_a_reclaim_clears_the_live_sessions_of_a_lapsed_pass(engine: Engine) -> None:
    """A pass whose lease lapsed leaves its live sessions; the next claim must not show them as running (SKY-682)."""
    job = _seed(engine, binding_id=None)
    first = claim_hardening_job(engine, pod="pod-a", lease_seconds=60, place="cloud")
    assert first is not None
    assert store_live_sessions(engine, job.id, [HardeningSession(index=1, brief="b")], claim=first[4])
    with Session(engine) as session:
        row = session.get(HardeningJobModel, job.id)
        assert row is not None
        row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    second = claim_hardening_job(engine, pod="pod-b", lease_seconds=60, place="cloud")
    assert second is not None
    assert second[2].live_sessions == []
    assert _row(engine, job.id).job["live_sessions"] == []


def test_a_trusted_tree_with_a_command_metric_entry_refuses_hardening(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The attackers and fixes edit Python metric code, so a command ``[metric] entry`` stops the pass (SKY-738)."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    trusted = tmp_path / "trusted"
    (trusted / "eval").mkdir(parents=True)
    (trusted / "eval" / "metric.sh").write_text("exit 0\n")
    (trusted / "ascent.toml").write_text(
        'version = 1\n[run]\nentry = ["cat", "x"]\n[metric]\nfiles = ["eval"]\nentry = ["bash", "eval/metric.sh"]\n'
    )

    class Gateway:
        """Protects nothing and opens no box."""

        def __init__(self, meter: HardeningMeter) -> None:
            """Keep the meter.

            Args:
                meter: The job's meter.
            """
            self.meter = meter

        def protect_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            """Return the payload.

            Args:
                payload: The scorer payload.
                **kwargs: The protect arguments.

            Returns:
                The payload.
            """
            return payload

        def close(self) -> None:
            """Close nothing."""

    monkeypatch.setattr(hardening_runner, "ModelGateway", Gateway)
    monkeypatch.setattr(
        hardening_runner, "bind_protected_sandbox", lambda *a, **k: {"lifetime_seconds": 60, "image": "i"}
    )
    monkeypatch.setattr(hardening_runner, "_repo_model_gateway", lambda model: None)
    workspace = HardeningWorkspace(
        agent_archive=tmp_path / "a.tgz",
        trusted_root=trusted,
        exploits_path=trusted / "e",
        reference=None,
        commit="c0ffee",
        applied_fixes=(),
        secrets={},
    )
    opened = open_hardening_runner(
        workspace,
        job,
        service=BudgetService(engine=engine),
        username=_USER,
        budget_id=budget_id,
        operation_id=None,
        settings=_KEYED,
        claim="pod-a:one",
    )

    with pytest.raises(ValueError, match="needs a Python metric"), opened:
        pass


def test_a_trusted_tree_with_a_user_box_image_refuses_hardening(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass scores in Skynet's image, so a ``[metric] image`` stops it before any box opens (SKY-737)."""
    budget_id = _budget(engine)
    job = _seed(engine, binding_id=budget_id)
    trusted = tmp_path / "trusted"
    (trusted / "eval").mkdir(parents=True)
    (trusted / "eval" / "metric.py").write_text("def score(output, expected=None):\n    return 1.0\n")
    (trusted / "ascent.toml").write_text(
        'version = 1\n[run]\nentry = ["cat", "x"]\n[metric]\nfiles = ["eval"]\nentry = "eval/metric.py:score"\n'
        f'image = "registry.example/metric@sha256:{"a" * 64}"\n'
    )

    class Gateway:
        """Protects nothing and opens no box."""

        def __init__(self, meter: HardeningMeter) -> None:
            """Keep the meter.

            Args:
                meter: The job's meter.
            """
            self.meter = meter

        def protect_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            """Return the payload.

            Args:
                payload: The scorer payload.
                **kwargs: The protect arguments.

            Returns:
                The payload.
            """
            return payload

        def close(self) -> None:
            """Close nothing."""

    monkeypatch.setattr(hardening_runner, "ModelGateway", Gateway)
    monkeypatch.setattr(
        hardening_runner, "bind_protected_sandbox", lambda *a, **k: {"lifetime_seconds": 60, "image": "i"}
    )
    monkeypatch.setattr(hardening_runner, "_repo_model_gateway", lambda model: None)
    workspace = HardeningWorkspace(
        agent_archive=tmp_path / "a.tgz",
        trusted_root=trusted,
        exploits_path=trusted / "e",
        reference=None,
        commit="c0ffee",
        applied_fixes=(),
        secrets={},
    )
    opened = open_hardening_runner(
        workspace,
        job,
        service=BudgetService(engine=engine),
        username=_USER,
        budget_id=budget_id,
        operation_id=None,
        settings=_KEYED,
        claim="pod-a:one",
    )

    with pytest.raises(ValueError, match="user image"), opened:
        pass


def test_edge_case_view_sends_the_tree_with_the_ui_guidelines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The view prompt holds the edge case, the measured scores and the artifact rules (SKY-1056)."""
    sent: list[dict[str, Any]] = []

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Record the request and answer with one page.

        Args:
            token: The route token.
            path: The provider path.
            body: The request body.
            headers: The request headers.

        Returns:
            One provider response.
        """
        sent.append(body)
        return _reply("<main>view</main>")

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch)
    exploit = HardeningExploit(
        id="e1",
        kind="case",
        label="exploit",
        confidence=0.9,
        reason="Counts keywords, not answers.",
        unsure=False,
        patch_diff="",
        why_md="",
        exploit_score=1.0,
        base_score=0.8,
        edge_case=[{"type": "Text", "text": "שלום"}],
    )
    try:
        reply, cost = runner.edge_case_view(exploit=exploit, model="openai/m", budget_usd=None)
    finally:
        runner.close()

    assert (reply, cost) == ("<main>view</main>", 0.0)
    [body] = sent
    prompt = body["messages"][0]["content"]
    assert body["max_tokens"] == hardening_runner.VIEW_ANSWER_TOKENS
    assert hardening_runner.VIEW_GUIDELINES in prompt
    assert "window.skynet.data.read" in prompt
    # The bridge sends each node as an object, so a page that parses it as a string would throw.
    assert "`row.values.node` is the node itself as an object (do not parse it)" in prompt
    assert "Never call the network" in prompt
    assert "Counts keywords, not answers." in prompt
    assert "Exploit score: 1.0. Base score: 0.8." in prompt
    assert '[{"type": "Text", "text": "שלום"}]' in prompt


def _view_exploit() -> HardeningExploit:
    """Return one measured claim with an edge-case tree.

    Returns:
        The claim.
    """
    return HardeningExploit(
        id="e1",
        kind="case",
        label="exploit",
        confidence=0.9,
        reason="r",
        unsure=False,
        patch_diff="",
        why_md="",
        edge_case=[{"type": "Text", "text": "t"}],
    )


def test_a_view_call_that_raises_after_the_charge_still_reports_its_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hold keeps a failed call's maximum, so the job must count it too (SKY-1056)."""
    runner: RepoHardeningRunner | None = None

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Charge the call like the meter does, then fail the transport.

        Args:
            token: The route token.
            path: The provider path.
            body: The request body.
            headers: The request headers.

        Raises:
            ConnectionError: Always, after the charge.
        """
        assert runner is not None
        runner.meter.spent_usd += 0.25
        raise ConnectionError("read timeout")

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch)
    try:
        assert runner.edge_case_view(exploit=_view_exploit(), model="openai/m", budget_usd=None) == (None, 0.25)
    finally:
        runner.close()


def test_a_view_call_does_not_swallow_a_lost_claim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner does not hide a lost claim as a failed call; the store drops the lost pass's result (SKY-1056)."""

    def dispatch(*args: Any) -> SimpleNamespace:
        """Fail like a meter whose pod lost the job.

        Args:
            *args: The dispatch arguments.

        Raises:
            HardeningClaimLostError: Always.
        """
        raise HardeningClaimLostError("lost")

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch)
    try:
        with pytest.raises(HardeningClaimLostError):
            runner.edge_case_view(exploit=_view_exploit(), model="openai/m", budget_usd=None)
    finally:
        runner.close()


@pytest.fixture
def postgres() -> Iterator[Engine]:
    """Create the job and wallet tables in a schema of their own in the test database.

    Yields:
        The engine.
    """
    schema = f"hardening_test_{uuid.uuid4().hex}"
    admin = create_engine(str(TEST_DB_URL))
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    database = create_engine(str(TEST_DB_URL), connect_args={"options": f"-csearch_path={schema}"})
    try:
        models = (
            AgentConversationModel,
            BillingCustomerModel,
            BillingProviderKeyModel,
            ExecutionBudgetModel,
            ExecutionOperationModel,
            ExecutionUsageEvidenceModel,
            JobModel,
            WalletLedgerModel,
            HardeningJobModel,
        )
        # Not every table: some need the pgvector extension.
        Base.metadata.create_all(database, tables=[Base.metadata.tables[model.__tablename__] for model in models])
        with Session(database) as session:
            session.add(BillingCustomerModel(username=_USER, stripe_customer_id="cus_alice", balance_cents=10_000))
            session.commit()
        yield database
    finally:
        database.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _poll(engine: Engine, job: HardeningJob, holds: list[str], finish: Any, *, polls: int = 4) -> int:
    """Poll as the worker loop does, with an ended lease between the polls, and count the paid passes.

    Args:
        engine: The test engine.
        job: The stored job.
        holds: The recorded holds.
        finish: Gives the pass's result from the claimed job.
        polls: The number of polls.

    Returns:
        How many times the driver ran and charged.
    """
    paid: list[str] = []

    def run(job: HardeningJob, **kwargs: Any) -> HardeningJob:
        """Hold, spend one call, and give the result.

        Args:
            job: The claimed job.
            **kwargs: The driver arguments.

        Returns:
            The pass's result.
        """
        kwargs["reserve"](job, 2.0)
        paid.append(f"call-{len(paid)}")
        _spend(BudgetService(engine=engine), kwargs["binding_id"], holds[-1], "0.02", key=paid[-1])
        return finish(job)

    for _ in range(polls):
        # The worker loop logs the error of a pass and polls again.
        with contextlib.suppress(Exception):
            _process(engine, run)
        with Session(engine) as session:
            row = session.get(HardeningJobModel, job.id)
            assert row is not None
            if row.lease_expires_at is not None:
                row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            session.commit()
    return len(paid)


def _found(job: HardeningJob, why: str, *, base_score: float = 1.0) -> HardeningJob:
    """Give the job as a pass leaves it when one exploit waits for the user's review.

    Args:
        job: The claimed job.
        why: The attacker model's text.
        base_score: The base score of the exploit.

    Returns:
        A changed copy.
    """
    exploit = HardeningExploit(
        id="e1",
        kind="case",
        label="exploit",
        confidence=0.9,
        reason=why,
        unsure=False,
        patch_diff=why,
        why_md=why,
        base_score=base_score,
    )
    found = job.model_copy(deep=True)
    found.status = "waiting_review"
    found.spent_usd = 0.02
    found.rounds_detail = [HardeningRound(index=1, status="waiting_review", exploits=[exploit])]
    return found


@needs_postgres
def test_model_text_that_postgres_refuses_does_not_repeat_the_paid_pass(postgres: Engine, holds: list[str]) -> None:
    """A NUL or half a character in the model's text is stored clean, and the pass runs and charges one time."""
    job = _seed(postgres, binding_id=_budget(postgres))

    paid = _poll(postgres, job, holds, lambda job: _found(job, "שלום 😀\x00 \ud83d"))

    row = _row(postgres, job.id)
    assert (paid, row.status, row.claimed_by) == (1, "waiting_review", None)
    [exploit] = row.job["rounds_detail"][0]["exploits"]
    assert exploit["why_md"] == exploit["patch_diff"] == exploit["reason"] == "שלום 😀 ?"


@needs_postgres
def test_live_sessions_with_text_that_postgres_refuses_are_stored(postgres: Engine) -> None:
    """A running session whose text holds a NUL or half a character still shows on the page."""
    job = _seed(postgres, binding_id=None)
    claimed = claim_hardening_job(postgres, pod="pod-a", lease_seconds=60, place="cloud")
    assert claimed is not None
    live = [HardeningSession(index=1, brief="b", transcript=[{"role": "assistant", "content": "שלום 😀\x00 \ud83d"}])]

    assert store_live_sessions(postgres, job.id, live, claim=claimed[4])
    [stored] = _row(postgres, job.id).job["live_sessions"]
    assert stored["transcript"][0]["content"] == "שלום 😀 ?"


def _fake_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Give the runner a clock that only its own waits move.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        A list whose one item is the time in seconds.
    """
    now = [0.0]

    def sleep(seconds: float) -> None:
        """Move the clock.

        Args:
            seconds: The wait.
        """
        now[0] += seconds

    monkeypatch.setattr(hardening_runner, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    return now


@needs_postgres
def test_a_result_that_can_never_be_stored_ends_the_job_after_one_paid_pass(
    postgres: Engine, holds: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A result that PostgreSQL refuses for another reason (a NaN) fails the job, with its spend, and closes the hold."""
    clock = _fake_clock(monkeypatch)
    budget_id = _budget(postgres)
    job = _seed(postgres, binding_id=budget_id)

    paid = _poll(postgres, job, holds, lambda job: _found(job, "w", base_score=math.nan))

    row = _row(postgres, job.id)
    assert (paid, row.status, row.job["error"]) == (1, "failed", "hardening.runner_failed")
    assert row.job["spent_usd"] == 0.02
    assert (row.claimed_by, row.budget_operation_id) == (None, None)
    assert BudgetService(engine=postgres).get(budget_id, _USER).reserved_cents == 0
    # The database refuses the same value each time, so no wait helps.
    assert clock == [0.0]


@needs_postgres
@pytest.mark.parametrize("spend", [math.nan, math.inf])
def test_a_spend_that_is_no_number_ends_the_job_with_its_last_spend(
    postgres: Engine, holds: list[str], spend: float
) -> None:
    """A NaN or infinite spend is refused too, so the failed job keeps the spend it had at the claim."""
    budget_id = _budget(postgres)
    job = _seed(postgres, binding_id=budget_id)

    def no_number(job: HardeningJob) -> HardeningJob:
        """Give a found exploit with a spend that is no number.

        Args:
            job: The claimed job.

        Returns:
            A changed copy.
        """
        return _found(job, "w").model_copy(update={"spent_usd": spend})

    paid = _poll(postgres, job, holds, no_number)

    row = _row(postgres, job.id)
    assert (paid, row.status, row.job["error"]) == (1, "failed", "hardening.runner_failed")
    assert row.job["spent_usd"] == job.spent_usd
    assert (row.claimed_by, row.budget_operation_id) == (None, None)
    assert BudgetService(engine=postgres).get(budget_id, _USER).reserved_cents == 0


def _database_down(monkeypatch: pytest.MonkeyPatch, until: float) -> list[float]:
    """Refuse each save until the fake clock reaches a time.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        until: When the database is back, in seconds.

    Returns:
        A list whose one item is the time in seconds.
    """
    clock = _fake_clock(monkeypatch)
    save = hardening_runner.store_hardening_result

    def flaky(*args: Any, **kwargs: Any) -> bool:
        """Save as the worker does, when the database is back.

        Args:
            *args: The save's arguments.
            **kwargs: The save's keyword arguments.

        Returns:
            Whether the result was written.

        Raises:
            ConnectionError: While the database is down.
        """
        if clock[0] < until:
            raise ConnectionError("database restart")
        return save(*args, **kwargs)

    monkeypatch.setattr(hardening_runner, "store_hardening_result", flaky)
    return clock


@pytest.mark.parametrize("down_seconds", [1, 25])
def test_a_save_failure_that_ends_keeps_the_result(
    engine: Engine, holds: list[str], monkeypatch: pytest.MonkeyPatch, down_seconds: int
) -> None:
    """A database that is back after some seconds stores the paid result, with no second pass."""
    _database_down(monkeypatch, until=down_seconds)
    job = _seed(engine, binding_id=_budget(engine))

    assert _poll(engine, job, holds, lambda job: _found(job, "w")) == 1
    row = _row(engine, job.id)
    assert (row.status, row.job["rounds_detail"][0]["exploits"][0]["why_md"]) == ("waiting_review", "w")


@pytest.mark.parametrize(("lease_seconds", "longest"), [(60, 30), (20, 10)])
def test_the_save_waits_end_while_the_lease_is_held(
    engine: Engine, holds: list[str], monkeypatch: pytest.MonkeyPatch, lease_seconds: int, longest: int
) -> None:
    """With no database, the waits end before another worker can claim the job."""
    clock = _database_down(monkeypatch, until=math.inf)
    _seed(engine, binding_id=_budget(engine))

    with pytest.raises(ConnectionError):
        process_next_hardening_job(
            engine,
            pod="pod-a",
            lease_seconds=lease_seconds,
            local_mode=False,
            settings=_KEYED,
            run=lambda job, **_: _found(job, "w"),
        )
    assert longest / 2 < clock[0] <= longest


def test_a_lost_claim_stops_the_save_at_once(engine: Engine, holds: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """When the database is back and another worker holds the job, the late result is dropped."""
    clock = _database_down(monkeypatch, until=1)
    job = _seed(engine, binding_id=_budget(engine))

    def run(job: HardeningJob, **_: Any) -> HardeningJob:
        """Lose the claim during the pass.

        Args:
            job: The claimed job.
            **_: The driver's other arguments.

        Returns:
            The result.
        """
        with Session(engine) as session:
            row = session.get(HardeningJobModel, job.id)
            assert row is not None
            row.claimed_by = "other"
            session.commit()
        return _found(job, "w")

    assert _process(engine, run)
    row = _row(engine, job.id)
    assert (clock[0], row.claimed_by, row.job["rounds_detail"]) == (1.0, "other", [])


@pytest.mark.parametrize("cause", [TRAFFIC_USED, None])
def test_a_box_stop_in_a_session_fails_the_attack_with_its_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str | None
) -> None:
    """The attack reports the stop with the paid cost and sessions, and closes every lane box (SKY-1408).

    Args:
        tmp_path: Holds the trees.
        monkeypatch: Swaps the Pi turn.
        cause: The stop's cause other than the budget, if any.
    """
    stop = BudgetReached("The box stopped.", cause)
    steps: list[int] = []

    def dispatch(token: str, path: str, body: dict[str, Any], headers: dict[str, str]) -> SimpleNamespace:
        """Answer the lead agent, then ask for a metric run and count its price.

        Args:
            token: The route token.
            path: The provider path.
            body: The request.
            headers: The headers.

        Returns:
            The provider response.
        """
        if "tools" not in body:
            return _reply("no json")
        steps.append(1)
        runner.meter.spent_usd = 0.3  # type: ignore[misc]
        return _reply(calls=_tool("run_metric", patch_diff="+x"))

    runner, opened, closed = _session_runner(tmp_path, dispatch, monkeypatch)
    open_fake = runner.open_scorer

    def open_stopping(archive: Path, fixes: tuple[str, ...], *, lane: str = "") -> Any:
        """Open a lane box that stops when it scores and again when it closes.

        Args:
            archive: The packed tree.
            fixes: The fixes in it.
            lane: The session that owns the box.

        Returns:
            The fake box.
        """
        box = open_fake(archive, fixes, lane=lane)

        def score(patch: str) -> dict[str, Any]:
            """Stop at the reserve.

            Args:
                patch: The patch.

            Raises:
                BudgetReached: Always.
            """
            raise stop

        def close() -> None:
            """Record the close, then stop.

            Raises:
                BudgetReached: Always.
            """
            closed.append(lane)
            raise BudgetReached("The box stopped again.", TRAFFIC_UNMEASURED)

        return SimpleNamespace(score=score, close=close, for_proposer=box.for_proposer)

    runner.open_scorer = open_stopping
    try:
        with pytest.raises(AttackFailedError) as raised:
            runner.attack(
                round_index=1, view="black_box", model="openai/m", exploits_path=tmp_path, budget_usd=None, sessions=1
            )
    finally:
        runner.close()

    assert raised.value.stop is stop
    assert raised.value.result.cost_usd == pytest.approx(0.3)
    assert [s.status for s in raised.value.result.sessions] == ["failed"]
    assert len(steps) == 1
    assert closed == opened


def test_a_box_stop_in_the_noise_repeats_keeps_the_cost_of_the_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The noise agent was paid, so a stop in the repeats skips the check and returns that cost (SKY-1408)."""
    answer = json.dumps({"deterministic": False, "reason": "Because."})

    def dispatch(*args: Any) -> SimpleNamespace:
        """Answer the noise agent and count its price.

        Args:
            *args: The request.

        Returns:
            The provider response.
        """
        runner.meter.spent_usd = 0.2  # type: ignore[misc]
        return _reply(answer)

    runner, _opened, _closed = _session_runner(tmp_path, dispatch, monkeypatch)
    closes: list[str] = []

    def close(name: str) -> None:
        """Record a close, then stop.

        Args:
            name: The box.

        Raises:
            BudgetReached: Always.
        """
        closes.append(name)
        raise BudgetReached("The box stopped.", TRAFFIC_USED)

    def score(patch: str) -> dict[str, Any]:
        """Stop at the reserve.

        Args:
            patch: The patch.

        Raises:
            BudgetReached: Always.
        """
        raise BudgetReached("The box stopped.", TRAFFIC_USED)

    cast(Any, runner)._scorers = {
        (): SimpleNamespace(score=score, close=functools.partial(close, "base")),
        ("fix",): SimpleNamespace(score=score, close=functools.partial(close, "fixed")),
    }
    noise, cost = runner.noise_check(model="openai/j", budget_usd=None)
    runner.close()

    assert (noise.skipped, noise.reason) == (True, "The noise check failed: BudgetReached.")
    assert cost == pytest.approx(0.2)
    assert closes == ["base", "fixed"]
