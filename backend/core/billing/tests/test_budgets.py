"""Verify durable budget admission and reconciliation without paid provider calls."""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session

from core.api.routers import execution_budgets
from core.api.routers.optimizations._local import execution_budget_view
from core.billing.budget_amounts import cent_units
from core.billing.budgets import (
    AccountFundsError,
    BudgetBoundExceededError,
    BudgetConflictError,
    BudgetFencedError,
    BudgetFundingLostError,
    BudgetInFlightError,
    BudgetInsufficientError,
    BudgetNotFoundError,
    BudgetService,
    BudgetTotalConflictError,
    BudgetUnreconciledError,
)
from core.billing.operation_pricing import OperationCharge, OperationQuote
from core.billing.pricing import ModelUsage
from core.billing.runtime import BudgetRuntime, UsagePendingError, generation_operation_key
from core.billing.service import StripeBillingService, committed_spend_cents, legacy_job_committed_cents
from core.billing.signals import BudgetReached
from core.billing.usage_tags import box_tag
from core.config import settings
from core.storage.models import (
    Base,
    BillingCustomerModel,
    ExecutionUsageEvidenceModel,
    JobModel,
    WalletLedgerModel,
)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Create a private transactional wallet database for each test."""
    database = create_engine(f"sqlite:///{tmp_path / 'budgets.db'}", connect_args={"timeout": 10})
    Base.metadata.create_all(database)
    with Session(database) as session:
        session.add_all(
            [
                BillingCustomerModel(
                    username=name, stripe_customer_id=f"local-{name}", balance_cents=50, grant_remaining=0
                )
                for name in ("alice", "bob")
            ]
        )
        session.commit()
    yield database
    database.dispose()


def _reserve(service: BudgetService, budget_id: str, key: str = "call", **kwargs: Any) -> Any:
    """Reserve a fully specified deterministic model request."""
    values = {
        "operation_key": key,
        "generation": 0,
        "phase": "setup",
        "cost_kind": "model",
        "request_fingerprint": "resolved-request",
        "price_snapshot": {"version": "fixture-v1"},
        "max_cents": 10,
    }
    values.update(kwargs)
    return service.reserve(budget_id, "alice", **values)


def _attached(service: BudgetService, total_cents: int, key: str = "draft", **kwargs: Any) -> Any:
    """Create a budget and attach it to a run, so run-phase work can use its limit."""
    budget = service.create("alice", total_cents, idempotency_key=key, **kwargs)
    return service.attach_to_job(budget.id, "alice", f"job-{key}", expected_revision=budget.revision)


def _balance(engine: Engine) -> int:
    """Read actual debited wallet balance independently of outstanding holds."""
    with Session(engine) as session:
        return session.get(BillingCustomerModel, "alice").balance_cents


@pytest.mark.parametrize("reason", ["user_cancelled", "user_paused", "budget_reached"])
@pytest.mark.parametrize("phase", ["setup", "run"])
def test_closed_admission_prevents_reserved_dispatch_but_accepts_existing_receipts(
    engine: Engine, reason: str, phase: str
) -> None:
    """Reject an unstarted paid request after stop while reconciling already dispatched usage.

    Args:
        engine: Private funded ledger database.
        reason: Terminal or paused admission stop recorded after reservation.
        phase: Setup or attached execution whose admission is stopped.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="stop-race")
    if phase == "run":
        service.attach_to_job(budget.id, "alice", "job", expected_revision=budget.revision)
    waiting = _reserve(service, budget.id, "waiting", phase=phase, max_cents=5)
    running = _reserve(service, budget.id, "running", phase=phase, max_cents=5)
    service.mark_dispatched(running.id, "alice")
    service.stop_admission(budget.id, "alice", reason=reason)
    with pytest.raises(BudgetConflictError, match="not admitting"):
        service.mark_dispatched(waiting.id, "alice", "must-not-start")
    assert service.get_operation(waiting.id, "alice").state == "reserved"
    assert service.get_operation(waiting.id, "alice").provider_request_id is None
    late = service.mark_dispatched(running.id, "alice", "already-dispatched")
    assert late.dispatch_claimed is False
    assert late.provider_request_id == "already-dispatched"
    service.settle(running.id, "alice", evidence_key="final", actual_cents=2, evidence={"actual": True})
    assert service.get_operation(running.id, "alice").state == "settled"
    assert service.get(budget.id, "alice").reserved_cents == 5


def test_legacy_commitments_protect_wallet_from_new_reservations(engine: Engine) -> None:
    """Keep active legacy ceilings covered when modern setup reserves the same wallet.

    Args:
        engine: Private funded ledger database.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="draft")
    with Session(engine) as session:
        session.add(
            JobModel(
                optimization_id="legacy",
                username="alice",
                status="running",
                payload_overview={"max_cost_cents": 30, "token_source": "managed"},
            )
        )
        session.commit()
    assert StripeBillingService(engine=engine).spendable_cents("alice") == 20
    assert service.get(budget.id, "alice").account_available_cents == 20
    with pytest.raises(BudgetInFlightError):
        _reserve(service, budget.id, max_cents=21)
    _reserve(service, budget.id, max_cents=20)
    assert StripeBillingService(engine=engine).spendable_cents("alice") == 0


def test_legacy_debit_consumes_its_own_commitment_only(engine: Engine) -> None:
    """Protect other legacy jobs and modern holds while the original legacy run settles.

    Args:
        engine: Private funded ledger database.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="draft")
    _reserve(service, budget.id, max_cents=20)
    with Session(engine) as session:
        session.add_all(
            [
                JobModel(
                    optimization_id=identity,
                    username="alice",
                    status="running",
                    payload_overview={"max_cost_cents": ceiling},
                )
                for identity, ceiling in [("finishing", 20), ("other", 10)]
            ]
        )
        session.commit()
    billing = StripeBillingService(engine=engine)
    usage = [ModelUsage(model="unpriced-fixture", input_tokens=1_000_000, output_tokens=0)]
    assert billing.debit_run("alice", usage, model=None, description="interactive") == 0
    assert billing.debit_run("alice", usage, model=None, description="legacy", optimization_id="finishing") == 20
    assert _balance(engine) == 30
    assert service.get(budget.id, "alice").reserved_cents == 20


def test_only_verified_budget_attachments_avoid_legacy_double_count(engine: Engine) -> None:
    """Exclude an actual matching root attachment and retain spoofed metadata commitments.

    Args:
        engine: Private funded ledger database.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="root")
    service.attach_to_job(budget.id, "alice", "protected", expected_revision=1)
    with Session(engine) as session:
        session.add_all(
            [
                JobModel(
                    optimization_id="protected",
                    username="alice",
                    status="running",
                    execution_budget_id=budget.id,
                    execution_budget_generation=0,
                    payload_overview={"max_cost_cents": 50},
                ),
                JobModel(
                    optimization_id="spoofed",
                    username="alice",
                    status="pending",
                    execution_budget_id=budget.id,
                    execution_budget_generation=0,
                    payload_overview={"max_cost_cents": 7},
                ),
            ]
        )
        session.commit()
        assert legacy_job_committed_cents(session, "alice") == 7
    _reserve(service, budget.id, phase="run", max_cents=10)
    assert StripeBillingService(engine=engine).spendable_cents("alice") == 33
    with Session(engine) as session:
        session.get(JobModel, "protected").execution_budget_generation = 99
        session.commit()
        assert legacy_job_committed_cents(session, "alice") == 57


def test_legacy_commitments_count_active_roots_and_byok_budget(engine: Engine) -> None:
    """Ignore terminal jobs, child duplicates, and other owners while retaining paused promises.

    Args:
        engine: Private funded ledger database.
    """
    with Session(engine) as session:
        session.add_all(
            [
                JobModel(
                    optimization_id=status, username="alice", status=status, payload_overview={"max_cost_cents": 5}
                )
                for status in (
                    "pending",
                    "validating",
                    "running",
                    "paused",
                    "completed",
                    "failed",
                    "cancelled",
                    "budget_reached",
                )
            ]
        )
        session.add_all(
            [
                JobModel(
                    optimization_id="byok",
                    username="alice",
                    status="running",
                    payload_overview={"max_cost_cents": 100, "token_source": "byok"},
                ),
                JobModel(
                    optimization_id="foreign",
                    username="bob",
                    status="running",
                    payload_overview={"max_cost_cents": 500},
                ),
            ]
        )
        session.commit()
        assert legacy_job_committed_cents(session, "alice") == 20 + committed_spend_cents(100, "byok")


def test_budget_creation_revision_and_owner(engine: Engine) -> None:
    """Keep creation retries stable and reject stale edits or another owner."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    assert service.create("alice", 20, idempotency_key="draft").id == budget.id
    assert service.find_by_creation_key("alice", "draft") == budget
    assert service.find_by_creation_key("alice", "missing") is None
    assert service.find_by_creation_key("bob", "draft") is None
    with pytest.raises(BudgetConflictError):
        service.create("alice", 21, idempotency_key="draft")
    with pytest.raises(BudgetNotFoundError):
        service.get(budget.id, "bob")
    attached = service.attach_to_job(budget.id, "alice", "job", expected_revision=1)
    _reserve(service, budget.id, max_cents=12, phase="run")
    with pytest.raises(BudgetTotalConflictError, match=r"minimum.*12") as rejected:
        service.update_total(budget.id, "alice", 11, expected_revision=attached.revision)
    assert rejected.value.current_total_cents == 20
    assert rejected.value.minimum_total_cents == 12
    changed = service.update_total(budget.id, "alice", 30, expected_revision=attached.revision)
    assert changed.revision == attached.revision + 1
    with pytest.raises(BudgetTotalConflictError) as stale:
        service.update_total(budget.id, "alice", 40, expected_revision=attached.revision)
    assert stale.value.current_total_cents == 30
    assert stale.value.minimum_total_cents == 12
    assert service.get(budget.id, "alice").total_cents == 30


def test_attachment_is_once_and_can_join_submission_transaction(engine: Engine) -> None:
    """Bind a single root job and roll attachment back with a failed submission."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    with Session(engine) as transaction:
        service.attach_to_job(budget.id, "alice", "job-first", expected_revision=1, session=transaction)
        transaction.rollback()
    assert service.get(budget.id, "alice").job_id is None
    attached = service.attach_to_job(budget.id, "alice", "job-first", expected_revision=1)
    assert attached.job_id == "job-first"
    assert service.attach_to_job(budget.id, "alice", "job-first", expected_revision=1) == attached
    with pytest.raises(BudgetConflictError):
        service.attach_to_job(budget.id, "alice", "job-second", expected_revision=attached.revision)


def test_submission_consumes_setup_authority_after_pending_tests_finish(engine: Engine) -> None:
    """Prevent stale draft tabs from admitting setup costs after successful submission."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id)
    with pytest.raises(BudgetInFlightError):
        service.attach_to_job(budget.id, "alice", "job", expected_revision=1)
    service.release(operation.id, "alice")
    service.attach_to_job(budget.id, "alice", "job", expected_revision=1)
    with pytest.raises(BudgetConflictError):
        _reserve(service, budget.id, "stale-tab")
    assert _reserve(service, budget.id, "run", phase="run").state == "reserved"


def test_unconfirmed_release_keeps_partial_usage_billed_and_frees_the_rest(engine: Engine) -> None:
    """Release only the unconfirmed rest of an old hold, and leave fresh work covered (SKY-784)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id)
    service.mark_dispatched(operation.id, "alice", "provider-1")
    service.settle(
        operation.id, "alice", evidence_key="partial", actual_cents="2.2", evidence={"failed": True}, final=False
    )
    long_ago = datetime.now(UTC) - timedelta(days=1)
    fresh = service.release_unconfirmed(operation.id, "alice", dispatched_before=long_ago, reason="no bill")
    assert (fresh.state, fresh.budget.reserved_cents) == ("pending", Decimal("7.8"))
    released = service.release_unconfirmed(
        operation.id, "alice", dispatched_before=datetime.now(UTC) + timedelta(seconds=1), reason="no bill"
    )
    assert released.state == "released"
    assert (released.budget.reserved_cents, released.budget.wallet_reserved_cents) == (0, 0)
    assert (released.budget.setup_spent_cents, released.budget.billed_cents) == (Decimal("2.2"), 3)
    again = service.release_unconfirmed(
        operation.id, "alice", dispatched_before=datetime.now(UTC) + timedelta(seconds=1), reason="no bill"
    )
    assert (again.state, again.budget.billed_cents) == ("released", 3)


def test_replayed_dispatch_and_pending_keep_the_return_window(engine: Engine) -> None:
    """Keep a replay that changes nothing from restarting the 404 release window (SKY-923)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id)
    service.mark_dispatched(operation.id, "alice", "provider-1")
    service.mark_pending(operation.id, "alice")
    time.sleep(0.01)
    returned = datetime.now(UTC)
    time.sleep(0.01)
    assert not service.mark_dispatched(operation.id, "alice").dispatch_claimed
    service.mark_dispatched(operation.id, "alice", "provider-1")
    service.mark_pending(operation.id, "alice")
    released = service.release_unconfirmed(
        operation.id,
        "alice",
        dispatched_before=datetime.now(UTC) + timedelta(seconds=1),
        returned_before=returned,
        reason="no bill",
    )
    assert released.state == "released"


def test_unconfirmed_release_keeps_live_and_quarantined_work_covered(engine: Engine) -> None:
    """Never release a call that may still run, or a known bill held for a bound problem (SKY-784)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    later = datetime.now(UTC) + timedelta(seconds=1)
    live = _reserve(service, budget.id, "live-batch", max_cents=5)
    service.mark_dispatched(live.id, "alice")
    assert service.release_unconfirmed(live.id, "alice", dispatched_before=later, reason="no bill").state == (
        "dispatched"
    )
    overrun = _reserve(service, budget.id, "overrun", max_cents=5)
    service.mark_dispatched(overrun.id, "alice")
    with pytest.raises(BudgetBoundExceededError):
        service.settle(overrun.id, "alice", evidence_key="overrun", actual_cents=6, evidence={"provider_request": "x"})
    kept = service.release_unconfirmed(overrun.id, "alice", dispatched_before=later, reason="key rotated")
    assert (kept.state, kept.budget.reserved_cents) == ("pending", 10)


def test_partial_failure_and_replay_settle_once(engine: Engine) -> None:
    """Keep partial failure usage charged and unknown remaining usage covered."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id)
    assert service.mark_dispatched(operation.id, "alice", "provider-1").dispatch_claimed
    assert not service.mark_dispatched(operation.id, "alice", "provider-1").dispatch_claimed
    partial = service.settle(
        operation.id,
        "alice",
        evidence_key="partial",
        actual_cents="2.2",
        evidence={"model": "fixture", "failed": True},
        final=False,
    )
    assert partial.state == "pending"
    assert partial.budget.setup_spent_cents == Decimal("2.2")
    assert partial.budget.reserved_cents == Decimal("7.8")
    assert partial.budget.available_cents == 20
    assert partial.budget.billed_cents == 3
    assert partial.budget.wallet_reserved_cents == 7
    with pytest.raises(BudgetUnreconciledError):
        service.release(operation.id, "alice")
    complete = service.settle(
        operation.id, "alice", evidence_key="final", actual_cents="3.1", evidence={"failed": True, "reconciled": True}
    )
    assert complete.state == "settled"
    assert complete.budget.reserved_cents == 0
    assert complete.budget.available_cents == 20
    assert complete.budget.billed_cents == 4
    assert (
        service.settle(
            operation.id,
            "alice",
            evidence_key="final",
            actual_cents="3.1",
            evidence={"failed": True, "reconciled": True},
        )
        == complete
    )
    assert _balance(engine) == 46
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(WalletLedgerModel)) == 2
        assert session.scalar(select(func.count()).select_from(ExecutionUsageEvidenceModel)) == 2


def test_aggregate_rounding_and_phase_cost_dimensions(engine: Engine) -> None:
    """Avoid a one-cent minimum for every subcall and retain phase/type attribution."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 10, idempotency_key="draft")
    for key, phase, kind, actual in [
        ("setup-model", "setup", "model", "0.1"),
        ("run-model", "run", "model", "0.2"),
        ("runtime", "run", "sandbox", "0.7"),
    ]:
        if key == "run-model":
            service.attach_to_job(budget.id, "alice", "job", expected_revision=1)
        operation = _reserve(service, budget.id, key, phase=phase, cost_kind=kind, max_cents=1)
        service.mark_dispatched(operation.id, "alice")
        service.settle(operation.id, "alice", evidence_key=key, actual_cents=actual, evidence={"cost_kind": kind})
    snapshot = service.get(budget.id, "alice")
    assert snapshot.setup_spent_cents == Decimal("0.1")
    assert snapshot.run_spent_cents == Decimal("0.9")
    assert snapshot.billed_cents == 1
    assert _balance(engine) == 49


def test_byok_model_scope_settles_at_zero(engine: Engine) -> None:
    """Keep provider-paid token cost outside both Total and the Skynet wallet."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 100, idempotency_key="draft")
    operation = _reserve(service, budget.id, max_cents=0, max_wallet_cents=0)
    assert operation.budget.reserved_cents == 0
    assert operation.budget.wallet_reserved_cents == 0
    service.mark_dispatched(operation.id, "alice")
    result = service.settle(
        operation.id,
        "alice",
        evidence_key="provider",
        actual_cents=0,
        actual_wallet_cents=0,
        evidence={"source": "byok", "provider_cost_cents": 27},
    )
    assert result.budget.external_spent_cents == 0
    assert result.budget.billed_cents == 0
    assert result.budget.available_cents == 100
    assert _balance(engine) == 50


def test_contention_differs_from_exhaustion(engine: Engine) -> None:
    """Report reversible in-flight contention separately from insufficient coverage."""
    service = BudgetService(engine=engine)
    budget = _attached(service, 20)
    first = _reserve(service, budget.id, "first", max_cents=15, phase="run")
    with pytest.raises(BudgetInFlightError):
        _reserve(service, budget.id, "second", max_cents=10, phase="run")
    with pytest.raises(BudgetInsufficientError):
        _reserve(service, budget.id, "oversize", max_cents=21, phase="run")
    service.release(first.id, "alice")
    assert _reserve(service, budget.id, "second", max_cents=10, phase="run").state == "reserved"


def test_limit_refusal_states_its_amounts_in_dollars(engine: Engine) -> None:
    """The wizard shows the limit in dollars, so the refusal it relays does too."""
    service = BudgetService(engine=engine)
    budget = _attached(service, 20)
    with pytest.raises(BudgetInsufficientError) as refused:
        _reserve(service, budget.id, "oversize", max_cents=21, phase="run")
    assert str(refused.value) == "The next operation needs up to $0.21, but only $0.20 of the $0.20 limit remain."


def test_setup_spend_bills_the_wallet_and_leaves_the_limit_to_the_run(engine: Engine) -> None:
    """Bill the setup check to the wallet only, so the run keeps its whole limit (SKY-925)."""
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 500
        session.commit()
    service = BudgetService(engine=engine)
    budget = service.create("alice", 100, idempotency_key="setup-wallet")
    setup = _reserve(service, budget.id, "setup-check", max_cents=60)
    service.mark_dispatched(setup.id, "alice")
    service.settle(setup.id, "alice", evidence_key="setup-usage", actual_cents=60, evidence={"usage": "setup"})
    attached = service.attach_to_job(budget.id, "alice", "job", expected_revision=budget.revision)
    assert attached.available_cents == 100

    run = _reserve(service, budget.id, "run-lease", phase="run", max_cents=100)

    assert run.state == "reserved"
    assert run.budget.billed_cents == 60
    assert run.budget.setup_spent_cents == 60
    with Session(engine) as session:
        descriptions = session.scalars(select(WalletLedgerModel.description)).all()
    assert [text.startswith("Optimization setup") for text in descriptions] == [True]


def test_a_settle_on_an_artifact_budget_labels_the_wallet_charge(engine: Engine) -> None:
    """Every settle on an artifact's budget shows "Artifact: AI help" in the wallet (SKY-1073)."""
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 500
        session.commit()
    service = BudgetService(engine=engine)
    budget = service.create("alice", 100, idempotency_key="artifact:a1", setup_in_total=True)
    setup = _reserve(service, budget.id, "labeled-call", max_cents=10)
    service.mark_dispatched(setup.id, "alice")
    service.settle(setup.id, "alice", evidence_key="usage", actual_cents=5, evidence={"usage": "x"})
    with Session(engine) as session:
        descriptions = session.scalars(select(WalletLedgerModel.description)).all()
    assert descriptions == ["Artifact: AI help"]


def test_setup_admission_is_bounded_by_the_wallet_not_the_limit(engine: Engine) -> None:
    """Admit setup work above the limit while the balance funds it (SKY-925)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="setup-bound")
    assert _reserve(service, budget.id, "above-limit", max_cents=30).state == "reserved"
    with pytest.raises(AccountFundsError, match="cannot fund"):
        _reserve(service, budget.id, "above-balance", max_cents=51)


def test_a_continuous_plan_budget_counts_setup_against_its_limit(engine: Engine) -> None:
    """A continuous-plan budget keeps the policy from before SKY-925: its limit bounds and counts setup."""
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 500
        session.commit()
    service = BudgetService(engine=engine)
    budget = service.create("alice", 100, idempotency_key="plan-cycle", setup_in_total=True)
    with pytest.raises(BudgetInsufficientError) as refused:
        _reserve(service, budget.id, "above-limit", max_cents=101)
    assert not isinstance(refused.value, AccountFundsError)
    setup = _reserve(service, budget.id, "setup-check", max_cents=60)
    service.mark_dispatched(setup.id, "alice")
    service.settle(setup.id, "alice", evidence_key="setup-usage", actual_cents=60, evidence={"usage": "setup"})

    attached = service.attach_to_job(budget.id, "alice", "job", expected_revision=budget.revision)

    assert attached.setup_in_total
    assert attached.available_cents == 40
    assert attached.limit_spent_cents == 60
    assert execution_budgets.budget_response(attached).run_spent_cents == 60
    assert execution_budgets.budget_response(attached).setup_in_total is True
    with pytest.raises(BudgetTotalConflictError) as lowered:
        service.update_total(budget.id, "alice", 59, expected_revision=attached.revision)
    assert lowered.value.minimum_total_cents == 60
    with pytest.raises(BudgetInsufficientError):
        _reserve(service, budget.id, "run-lease", phase="run", max_cents=41)


def test_the_job_view_counts_setup_spend_of_a_setup_in_total_budget(engine: Engine) -> None:
    """Report setup in a ``setup_in_total`` job's run spend, so the run notice suggests a limit update_total accepts."""
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 500
        session.commit()
    service = BudgetService(engine=engine)
    budget = service.create("alice", 100, idempotency_key="job-view", setup_in_total=True)
    setup = _reserve(service, budget.id, "setup-check", max_cents=60)
    service.mark_dispatched(setup.id, "alice")
    service.settle(setup.id, "alice", evidence_key="setup-usage", actual_cents=60, evidence={"usage": "setup"})
    service.attach_to_job(budget.id, "alice", "job", expected_revision=budget.revision)
    _reserve(service, budget.id, "run-lease", phase="run", max_cents=10)

    view = execution_budget_view(
        SimpleNamespace(engine=engine), {"execution_budget_id": budget.id, "username": "alice"}
    )

    assert view is not None
    assert view["run_spent_cents"] == 60
    assert "username" not in view
    assert "account_available_cents" not in view
    # RunLifecycleNotice.tsx suggests run spend plus reservations plus one cent.
    suggested = int(view["run_spent_cents"] + view["reserved_cents"]) + 1
    current = service.get(budget.id, "alice")
    assert (
        service.update_total(budget.id, "alice", suggested, expected_revision=current.revision).total_cents == suggested
    )


def test_a_wizard_budget_leaves_setup_out_of_its_limit(engine: Engine) -> None:
    """Only a continuous-plan budget counts setup; every other budget bills setup to the wallet alone."""
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 500
        session.commit()
    service = BudgetService(engine=engine)
    budget = service.create("alice", 100, idempotency_key="wizard")
    setup = _reserve(service, budget.id, "setup-check", max_cents=60)
    service.mark_dispatched(setup.id, "alice")
    service.settle(setup.id, "alice", evidence_key="setup-usage", actual_cents=60, evidence={"usage": "setup"})

    attached = service.attach_to_job(budget.id, "alice", "job", expected_revision=budget.revision)

    assert not attached.setup_in_total
    assert attached.available_cents == 100
    assert execution_budgets.budget_response(attached).run_spent_cents == 0
    assert execution_budgets.budget_response(attached).setup_in_total is False


def test_a_continuous_plan_check_keeps_one_lease_of_its_limit(engine: Engine) -> None:
    """A plan cycle's check leaves the run's first lease of the limit and of the balance (SKY-923)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 40, idempotency_key="plan-lease", setup_in_total=True)
    runtime = BudgetRuntime(
        service, username="alice", budget_id=budget.id, generation=0, phase="setup", wait_timeout=0, keep_cents=10
    )

    with pytest.raises(BudgetInsufficientError, match=r"needs up to \$0\.41"):
        runtime.reserve(_quote(31), operation_key="over", cost_kind="model")
    assert runtime.reserve(_quote(30), operation_key="fits", cost_kind="model").state == "reserved"


def test_wallet_holds_span_budgets_and_protect_against_legacy_debits(engine: Engine) -> None:
    """Keep covered funding unavailable to other drafts and older interactive surfaces."""
    service = BudgetService(engine=engine)
    first = service.create("alice", 100, idempotency_key="first")
    second = service.create("alice", 100, idempotency_key="second")
    _reserve(service, first.id, max_cents=45)
    with pytest.raises(BudgetInFlightError):
        _reserve(service, second.id, max_cents=10)
    billing = StripeBillingService(engine=engine)
    assert billing.spendable_cents("alice") == 5
    billed = billing.debit_run(
        "alice", [ModelUsage("unpriced-fixture", 1_000_000, 0)], model="unpriced-fixture", description="legacy surface"
    )
    assert billed == 5
    assert _balance(engine) == 45
    assert service.get(first.id, "alice").wallet_reserved_cents == 45


def test_fencing_releases_only_undispatched_work(engine: Engine) -> None:
    """Fence old dispatch and wait for unresolved prior-generation costs before recovery."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 30, idempotency_key="draft")
    not_started = _reserve(service, budget.id, "not-started")
    dispatched = _reserve(service, budget.id, "started")
    service.mark_dispatched(dispatched.id, "alice")
    fenced = service.fence_generation(budget.id, "alice", expected_generation=0)
    assert fenced.generation == 1
    assert fenced.reserved_cents == 10
    assert service.get_operation(not_started.id, "alice").state == "released"
    with pytest.raises(BudgetFencedError):
        service.mark_dispatched(not_started.id, "alice")
    with pytest.raises(BudgetFencedError):
        _reserve(service, budget.id, "old-worker")
    with pytest.raises(BudgetUnreconciledError):
        _reserve(service, budget.id, "new-worker", generation=1)
    late = service.mark_dispatched(dispatched.id, "alice", provider_request_id="provider-late")
    assert late.provider_request_id == "provider-late"
    assert late.dispatch_claimed is False
    service.settle(dispatched.id, "alice", evidence_key="late-provider", actual_cents=2, evidence={"reconciled": True})
    assert _reserve(service, budget.id, "new-worker", generation=1).generation == 1


def test_evidence_conflicts_do_not_mutate_original_charge(engine: Engine) -> None:
    """Reject changed payloads under the same immutable usage event identity."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id)
    service.mark_dispatched(operation.id, "alice")
    service.settle(operation.id, "alice", evidence_key="usage", actual_cents=2, evidence={"cache_read": 10})
    with pytest.raises(BudgetConflictError):
        service.settle(operation.id, "alice", evidence_key="usage", actual_cents=4, evidence={"cache_read": 0})
    assert _balance(engine) == 48
    with Session(engine) as session:
        event = session.scalar(select(ExecutionUsageEvidenceModel))
        assert event.evidence == {"cache_read": 10}


def test_pending_evidence_is_immutable_without_inventing_a_charge(engine: Engine) -> None:
    """Preserve an incomplete receipt durably without claiming zero actual usage."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id)
    service.mark_dispatched(operation.id, "alice")
    for _ in range(2):
        service.mark_pending(operation.id, "alice", evidence_key="receipt", evidence={"cpu_ms": 100, "network": None})
    with pytest.raises(BudgetConflictError, match="immutable"):
        service.mark_pending(operation.id, "alice", evidence_key="receipt", evidence={"cpu_ms": 200})
    with Session(engine) as session:
        events = list(session.scalars(select(ExecutionUsageEvidenceModel)))
        assert len(events) == 1
        assert events[0].issue == "usage_pending"
        assert events[0].evidence == {"cpu_ms": 100, "network": None}
        assert events[0].billed_cents == 0
    assert service.get(budget.id, "alice").reserved_cents == 10
    assert _balance(engine) == 50


def test_explicit_resume_requires_reconciliation_and_is_not_triggered_by_funding(engine: Engine) -> None:
    """Keep stopped envelopes closed through top-ups until the lifecycle coordinator resumes."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    attached = service.attach_to_job(budget.id, "alice", "job-one", expected_revision=1)
    operation = _reserve(service, budget.id, phase="run")
    service.mark_dispatched(operation.id, "alice")
    service.stop_admission(budget.id, "alice", reason="paused")
    changed = service.update_total(budget.id, "alice", 30, expected_revision=attached.revision)
    assert changed.state == "closed"
    with pytest.raises(BudgetUnreconciledError):
        service.resume_admission(budget.id, "alice", expected_generation=0)
    service.settle(operation.id, "alice", evidence_key="receipt", actual_cents=2, evidence={"measured": True})
    with pytest.raises(BudgetFencedError):
        service.resume_admission(budget.id, "alice", expected_generation=1)
    assert service.resume_admission(budget.id, "alice", expected_generation=0).state == "attached"


@pytest.mark.parametrize("reason", ["user_cancelled", "user_paused"])
def test_a_later_non_user_stop_keeps_the_user_stop_reason(engine: Engine, reason: str) -> None:
    """Keep a user's stop reason against later stops, so only the user's own resume reopens it (SKY-814).

    Args:
        engine: Private funded ledger database.
        reason: The reason the user's cancel or pause closes admission with.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="user-stop")
    service.attach_to_job(budget.id, "alice", "job", expected_revision=budget.revision)
    service.stop_admission(budget.id, "alice", reason="budget_reached")
    assert service.stop_admission(budget.id, "alice", reason=reason).blocked_reason == reason

    for later in ("budget_reached", "job_failed"):
        kept = service.stop_admission(budget.id, "alice", reason=later)
        assert (kept.state, kept.blocked_reason) == ("closed", reason)
    swept = service.resume_admission(budget.id, "alice", expected_generation=0, automatic=True)
    assert (swept.state, swept.blocked_reason) == ("closed", reason)
    resumed = service.resume_admission(budget.id, "alice", expected_generation=0)
    assert (resumed.state, resumed.blocked_reason) == ("attached", None)
    assert service.stop_admission(budget.id, "alice", reason="budget_reached").blocked_reason == "budget_reached"


def test_a_cancel_replaces_a_pause_reason(engine: Engine) -> None:
    """Let a user's cancel replace the user's earlier pause as the stop reason (SKY-814).

    Args:
        engine: Private funded ledger database.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="pause-then-cancel")
    service.attach_to_job(budget.id, "alice", "job", expected_revision=budget.revision)
    service.stop_admission(budget.id, "alice", reason="user_paused")

    assert service.stop_admission(budget.id, "alice", reason="user_cancelled").blocked_reason == "user_cancelled"


def test_overrun_retains_evidence_and_coverage_without_unbounded_debit(engine: Engine) -> None:
    """Quarantine reported usage above a verified bound instead of charging beyond it."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id, max_cents=5)
    admitted = _reserve(service, budget.id, "already-admitted", max_cents=2)
    service.mark_dispatched(operation.id, "alice")
    with pytest.raises(BudgetBoundExceededError):
        service.settle(
            operation.id, "alice", evidence_key="overrun", actual_cents=6, evidence={"provider_request": "x"}
        )
    snapshot = service.get(budget.id, "alice")
    assert snapshot.state == "blocked"
    assert snapshot.reserved_cents == 7
    assert _balance(engine) == 50
    with Session(engine) as session:
        event = session.scalar(select(ExecutionUsageEvidenceModel))
        assert event.actual_units == cent_units(6)
        assert event.issue == "bound_exceeded"
    with pytest.raises(BudgetConflictError):
        _reserve(service, budget.id, "next")
    with pytest.raises(BudgetConflictError, match="quarantined"):
        service.mark_dispatched(admitted.id, "alice")
    assert service.stop_admission(budget.id, "alice", reason="paused").state == "blocked"
    with pytest.raises(BudgetConflictError):
        service.resume_admission(budget.id, "alice", expected_generation=0)


def test_removed_funding_keeps_usage_pending(engine: Engine) -> None:
    """Retain reconciliation evidence if an external wallet adjustment removes funding."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id, max_cents=5)
    service.mark_dispatched(operation.id, "alice")
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 0
        session.commit()
    with pytest.raises(BudgetFundingLostError):
        service.settle(operation.id, "alice", evidence_key="usage", actual_cents=3, evidence={"measured": True})
    assert service.get(budget.id, "alice").reserved_cents == 5


def test_no_charge_or_release_for_work_without_dispatch(engine: Engine) -> None:
    """Release unstarted reservations without manufacturing usage or a charge."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id)
    with pytest.raises(BudgetConflictError):
        service.settle(operation.id, "alice", evidence_key="invalid", actual_cents=1, evidence={})
    assert service.release(operation.id, "alice").state == "released"
    assert service.release(operation.id, "alice").state == "released"
    assert _balance(engine) == 50
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ExecutionUsageEvidenceModel)) == 0


def test_refused_dispatch_is_rejected_only_without_any_provider_trace(engine: Engine) -> None:
    """Return coverage for a refusal, retained or not, never for work that may have started."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    refusal = {"evidence_key": "refusal", "evidence": {"status_code": 400}}
    operation = _reserve(service, budget.id)
    with pytest.raises(BudgetConflictError):
        service.reject(operation.id, "alice", **refusal)
    service.mark_dispatched(operation.id, "alice")
    assert service.reject(operation.id, "alice", **refusal).state == "released"
    assert service.reject(operation.id, "alice", **refusal).state == "released"
    assert service.get(budget.id, "alice").reserved_cents == 0
    assert _balance(engine) == 50
    with Session(engine) as session:
        evidence = session.scalar(select(ExecutionUsageEvidenceModel))
        assert (evidence.issue, evidence.final, evidence.billed_cents) == ("rejected", True, 0)
    started = _reserve(service, budget.id, key="started")
    service.mark_dispatched(started.id, "alice", "provider-session")
    with pytest.raises(BudgetUnreconciledError):
        service.reject(started.id, "alice", **refusal)
    retained = _reserve(service, budget.id, key="retained")
    service.mark_dispatched(retained.id, "alice")
    service.mark_pending(retained.id, "alice", evidence_key="answer", evidence={"status_code": 429})
    assert service.reject(retained.id, "alice", **refusal).state == "released"
    partial = _reserve(service, budget.id, key="partial")
    service.mark_dispatched(partial.id, "alice")
    service.settle(
        partial.id, "alice", evidence_key="partial", actual_cents="0.5", evidence={"seen": True}, final=False
    )
    with pytest.raises(BudgetUnreconciledError):
        service.reject(partial.id, "alice", **refusal)
    assert service.get(budget.id, "alice").pending_operations == 2


def test_attempt_identity_binds_configuration_and_retry_number(engine: Engine) -> None:
    """Reserve each paid retry separately while identical HTTP delivery reuses its hold."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 30, idempotency_key="draft")
    first = _reserve(service, budget.id)
    assert _reserve(service, budget.id).id == first.id
    with pytest.raises(BudgetConflictError):
        _reserve(service, budget.id, request_fingerprint="different")
    second = _reserve(service, budget.id, attempt=1)
    assert second.id != first.id
    assert second.budget.reserved_cents == 20


def test_concurrent_wallet_reservations_cannot_overcommit(engine: Engine) -> None:
    """Serialize separate budget admissions against the same prepaid account."""
    service = BudgetService(engine=engine)
    budgets = [service.create("alice", 100, idempotency_key=key).id for key in ("one", "two")]
    barrier = Barrier(2)

    def reserve(budget_id: str) -> str:
        """Race independent requests after both threads have reached admission."""
        barrier.wait(timeout=5)
        try:
            return _reserve(service, budget_id, max_cents=40).state
        except BudgetInFlightError:
            return "contended"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(reserve, budgets))
    assert sorted(outcomes) == ["contended", "reserved"]
    assert StripeBillingService(engine=engine).spendable_cents("alice") == 10


def test_concurrent_duplicate_dispatch_has_one_sender(engine: Engine) -> None:
    """Give only one competing delivery the authority to send a physical request."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    operation = _reserve(service, budget.id)
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(
            executor.map(lambda _: service.mark_dispatched(operation.id, "alice").dispatch_claimed, range(2))
        )
    assert sorted(outcomes) == [False, True]
    assert service.get(budget.id, "alice").reserved_cents == 10


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-1", "0.0000000001"])
def test_amounts_reject_unrepresentable_values(amount: str) -> None:
    """Reject unknown or silently rounded charges at the accounting boundary."""
    with pytest.raises(ValueError):
        cent_units(amount)


def test_kept_room_refuses_work_that_would_spend_into_it(engine: Engine) -> None:
    """Count the room a setup_in_total check must leave as part of what its work needs (SKY-923)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="keep", setup_in_total=True)
    with pytest.raises(BudgetInsufficientError) as refused:
        _reserve(service, budget.id, "over", max_cents=11, keep_cents=10)
    assert str(refused.value) == "The next operation needs up to $0.21, but only $0.20 of the $0.20 limit remain."
    first = _reserve(service, budget.id, "fits", max_cents=6, keep_cents=10)
    with pytest.raises(BudgetInFlightError) as waiting:
        _reserve(service, budget.id, "second", max_cents=5, keep_cents=10)
    assert waiting.value.scope_units == cent_units(15)
    service.mark_dispatched(first.id, "alice", "request-one")
    service.settle(first.id, "alice", evidence_key="done", actual_cents=6, actual_wallet_cents=6, evidence={})
    with pytest.raises(BudgetInsufficientError):
        _reserve(service, budget.id, "second", max_cents=5, keep_cents=10)
    assert _reserve(service, budget.id, "second", max_cents=4, keep_cents=10).state == "reserved"


def test_kept_room_refuses_a_coverage_extension_into_it(engine: Engine) -> None:
    """Admit a setup_in_total box's extra slice only while the kept room stays unspent (SKY-923)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="keep-slices", setup_in_total=True)
    box = _reserve(service, budget.id, "box", cost_kind="sandbox", max_cents=5, keep_cents=10)
    service.mark_dispatched(box.id, "alice", "session-one")
    with pytest.raises(BudgetInFlightError):
        service.extend_coverage(
            box.id, "alice", evidence_key="wait", max_cents=11, max_wallet_cents=11, evidence={}, keep_cents=10
        )
    with pytest.raises(BudgetInsufficientError):
        service.extend_coverage(
            box.id, "alice", evidence_key="over", max_cents=16, max_wallet_cents=16, evidence={}, keep_cents=10
        )
    service.extend_coverage(
        box.id, "alice", evidence_key="fits", max_cents=10, max_wallet_cents=10, evidence={}, keep_cents=10
    )
    assert service.get(budget.id, "alice").reserved_cents == 10


def test_coverage_can_grow_as_far_as_the_free_funds(engine: Engine) -> None:
    """Take what other work leaves free in one step, repeat the same answer, and refuse when nothing is free."""
    service = BudgetService(engine=engine)
    free = _balance(engine) - 10
    other = service.create("alice", 10, idempotency_key="other", uncapped=True)
    _reserve(service, other.id, "other", max_cents=10)
    budget = service.create("alice", 1, idempotency_key="box", uncapped=True)
    box = _reserve(service, budget.id, "box", cost_kind="sandbox", max_cents="1.5")
    service.mark_dispatched(box.id, "alice", "session-one")
    much: dict[str, Any] = {"max_cents": free + 50, "max_wallet_cents": free + 50, "evidence": {}}
    with pytest.raises(AccountFundsError):
        service.extend_coverage(box.id, "alice", evidence_key="whole", **much)

    grown = [
        service.extend_coverage(box.id, "alice", evidence_key="part", up_to_funds=True, **much).max_cents
        for _ in range(2)
    ]

    assert grown == [free, free]
    assert service.get(budget.id, "alice").reserved_cents == free
    with pytest.raises(BudgetInFlightError):
        service.extend_coverage(box.id, "alice", evidence_key="none", up_to_funds=True, **much)
    service.settle(box.id, "alice", evidence_key="end", actual_cents=free, actual_wallet_cents=free, evidence={})
    assert _balance(engine) == 10


def test_capped_reservation_keeps_one_lease_of_the_account_funds(engine: Engine) -> None:
    """Refuse a setup_in_total hold that would leave the balance below the kept room (SKY-923)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 1000, idempotency_key="keep-wallet", setup_in_total=True)
    with pytest.raises(AccountFundsError, match="cannot fund"):
        _reserve(service, budget.id, "over", max_cents=21, keep_cents=30)
    assert _reserve(service, budget.id, "fits", max_cents=20, keep_cents=30).state == "reserved"


def test_kept_funds_wait_for_covered_work_that_holds_them(engine: Engine) -> None:
    """Report in-flight work when only a running hold blocks the kept room of the funds (SKY-923)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 1000, idempotency_key="keep-wallet-flight", setup_in_total=True)
    _reserve(service, budget.id, "running", max_cents=20)
    with pytest.raises(BudgetInFlightError):
        _reserve(service, budget.id, "setup", max_cents=20, keep_cents=20)


def test_uncapped_budget_keeps_one_lease_of_the_account_funds(engine: Engine) -> None:
    """Keep the room of the funds for an uncapped hold too, because submit checks its balance as well (SKY-923)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 5, idempotency_key="keep-wallet-uncapped", uncapped=True, setup_in_total=True)
    with pytest.raises(AccountFundsError, match="cannot fund"):
        _reserve(service, budget.id, "over", max_cents=21, keep_cents=30)
    assert _reserve(service, budget.id, "fits", max_cents=20, keep_cents=30).state == "reserved"


def test_uncapped_budget_admits_past_its_total_until_the_account_runs_dry(engine: Engine) -> None:
    """Skip the total checks for an uncapped budget while the wallet still gates admission."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 5, idempotency_key="draft", uncapped=True)
    assert budget.uncapped is True
    assert budget.available_cents == 50
    with pytest.raises(BudgetConflictError):
        service.create("alice", 5, idempotency_key="draft")
    _reserve(service, budget.id, key="first", max_cents=30)
    _reserve(service, budget.id, key="second", max_cents=15)
    assert service.get(budget.id, "alice").available_cents == 5
    with pytest.raises(AccountFundsError, match="cannot fund"):
        _reserve(service, budget.id, key="third", max_cents=60)


def test_uncapped_flag_is_versioned_like_the_total(engine: Engine) -> None:
    """Bump the revision when only the mode changes and keep replays on the original fingerprint."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="draft")
    assert budget.uncapped is False
    assert service.create("alice", 20, idempotency_key="draft").id == budget.id
    with pytest.raises(BudgetConflictError):
        service.create("alice", 20, idempotency_key="draft", uncapped=True)
    lifted = service.update_total(budget.id, "alice", 20, expected_revision=1, uncapped=True)
    assert lifted.uncapped is True
    assert lifted.revision == 2
    assert lifted.available_cents == 50
    attached = service.attach_to_job(budget.id, "alice", "job", expected_revision=2)
    _reserve(service, budget.id, max_cents=30, phase="run")
    with pytest.raises(BudgetTotalConflictError):
        service.update_total(budget.id, "alice", 20, expected_revision=attached.revision)
    capped = service.update_total(budget.id, "alice", 30, expected_revision=attached.revision)
    assert capped.uncapped is False
    assert capped.revision == attached.revision + 1
    assert capped.available_cents == 0


def test_recovered_generation_can_repeat_a_logical_operation(engine: Engine) -> None:
    """Admit the same logical work again after recovery fences the interrupted generation."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 10, idempotency_key="recovery-repeat")
    service.attach_to_job(budget.id, "alice", "repeat-job", expected_revision=budget.revision)
    quote = OperationQuote(
        request_fingerprint="scorer-box",
        maximum=OperationCharge(total=Decimal(1), wallet=Decimal(1)),
        price_snapshot={"version": "fixture-v1"},
    )

    def runtime(generation: int) -> BudgetRuntime:
        """Bind a run-phase runtime to one execution generation."""
        return BudgetRuntime(service, username="alice", budget_id=budget.id, generation=generation, phase="run")

    first = runtime(0).reserve(quote, operation_key="repo-scorer:repeat-job", cost_kind="sandbox", role="runtime")
    service.release(first.id, "alice")
    service.fence_generation(budget.id, "alice", expected_generation=0)
    second = runtime(1).reserve(quote, operation_key="repo-scorer:repeat-job", cost_kind="sandbox", role="runtime")
    retried = runtime(1).reserve(quote, operation_key="repo-scorer:repeat-job", cost_kind="sandbox", role="runtime")

    assert second.id != first.id
    assert retried.id == second.id
    assert generation_operation_key("k" * 128, 3).endswith("#g3")
    assert len(generation_operation_key("k" * 128, 3)) <= 128


def test_sandbox_coverage_grows_only_through_admission(engine: Engine) -> None:
    """Admit each extra slice like new work, record it once, and keep settlement capped at the grown bound."""
    service = BudgetService(engine=engine)
    budget = _attached(service, 30, "slices")
    box = _reserve(service, budget.id, "box", cost_kind="sandbox", max_cents=10, phase="run")
    model = _reserve(service, budget.id, "model", max_cents=5, phase="run")
    with pytest.raises(BudgetConflictError, match="running sandbox"):
        service.extend_coverage(
            box.id, "alice", evidence_key="early", max_cents=12, max_wallet_cents=12, evidence={"lifetime_ms": 2}
        )
    service.mark_dispatched(box.id, "alice", "session-one")
    service.mark_dispatched(model.id, "alice", "request-one")
    with pytest.raises(BudgetConflictError, match="running sandbox"):
        service.extend_coverage(
            model.id, "alice", evidence_key="model", max_cents=12, max_wallet_cents=12, evidence={"lifetime_ms": 2}
        )
    with pytest.raises(BudgetConflictError, match="grow"):
        service.extend_coverage(
            box.id, "alice", evidence_key="shrink", max_cents=10, max_wallet_cents=10, evidence={"lifetime_ms": 2}
        )
    with pytest.raises(BudgetInFlightError):
        service.extend_coverage(
            box.id, "alice", evidence_key="wait", max_cents=26, max_wallet_cents=26, evidence={"lifetime_ms": 2}
        )
    with pytest.raises(BudgetInsufficientError):
        service.extend_coverage(
            box.id, "alice", evidence_key="over", max_cents=41, max_wallet_cents=41, evidence={"lifetime_ms": 3}
        )
    for _ in range(2):
        service.extend_coverage(
            box.id, "alice", evidence_key="slice-2", max_cents=20, max_wallet_cents=20, evidence={"lifetime_ms": 2}
        )
        assert service.get(budget.id, "alice").reserved_cents == 25
    with pytest.raises(BudgetConflictError, match="different bound"):
        service.extend_coverage(
            box.id, "alice", evidence_key="slice-2", max_cents=22, max_wallet_cents=22, evidence={"lifetime_ms": 2}
        )
    with pytest.raises(BudgetBoundExceededError):
        service.settle(box.id, "alice", evidence_key="stop-over", actual_cents=21, actual_wallet_cents=21, evidence={})
    service.settle(box.id, "alice", evidence_key="stop", actual_cents=18, actual_wallet_cents=18, evidence={})
    assert service.get(budget.id, "alice").reserved_cents == 5


@pytest.mark.parametrize(("environment_name", "funded"), [("staging", False), ("skynet-pr-662", True)])
def test_new_account_without_wallet_row_funds_budget_only_in_preview(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, environment_name: str, funded: bool
) -> None:
    """A brand-new account's preview grant funds a budget; elsewhere it still has no funded wallet."""
    monkeypatch.setattr(settings, "preview_grant_cents", 1000)
    monkeypatch.setattr(settings, "app_environment", environment_name)
    service = BudgetService(engine=engine)
    if not funded:
        with pytest.raises(BudgetInsufficientError):
            service.create("carol", 100, idempotency_key="first")
        return
    budget = service.create("carol", 100, idempotency_key="first")
    assert budget.total_cents == 100
    with Session(engine) as session:
        assert session.get(BillingCustomerModel, "carol").grant_remaining == 1000


def _setup_runtime(service: BudgetService, budget_id: str, *, phase: str = "setup", wait: float = 600) -> BudgetRuntime:
    """Bind a runtime whose default wait would hang a test that wrongly waits."""
    return BudgetRuntime(service, username="alice", budget_id=budget_id, generation=0, phase=phase, wait_timeout=wait)


def _quote(cents: int) -> OperationQuote:
    """Bound one deterministic operation at ``cents``."""
    return OperationQuote(
        request_fingerprint=f"op-{cents}",
        maximum=OperationCharge(total=Decimal(cents), wallet=Decimal(cents)),
        price_snapshot={"version": "fixture-v1"},
    )


def test_in_flight_refusal_carries_the_limit_arithmetic(engine: Engine) -> None:
    """A wait-for-room refusal says how much the work needs and how much of the limit is unspent."""
    service = BudgetService(engine=engine)
    budget = _attached(service, 40, "arithmetic")
    _reserve(service, budget.id, "box", cost_kind="sandbox", max_cents=10, phase="run")
    with pytest.raises(BudgetInFlightError) as refused:
        _reserve(service, budget.id, "call", max_cents=35, phase="run")

    assert refused.value.scope_units == cent_units(35)
    assert refused.value.room_units == cent_units(40)


def test_setup_check_is_bounded_by_the_balance_not_the_limit(engine: Engine) -> None:
    """A setup check bills only the wallet, so its own boxes never make it wait for limit room (SKY-925)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 40, idempotency_key="own-boxes")
    runtime = _setup_runtime(service, budget.id, wait=0)
    box = runtime.reserve(_quote(10), operation_key="box", cost_kind="sandbox", role="runtime")
    runtime.pin(box.id, cent_units(box.max_cents))

    assert runtime.reserve(_quote(35), operation_key="call", cost_kind="model").state == "reserved"
    with pytest.raises(AccountFundsError, match="cannot fund"):
        runtime.reserve(_quote(51), operation_key="unfunded", cost_kind="model")


def test_setup_check_refuses_at_once_when_only_its_own_boxes_hold_the_funds(engine: Engine) -> None:
    """A check's open boxes never free funds while it waits, so it refuses on the balance instead of hanging."""
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 500
        session.commit()
    service = BudgetService(engine=engine)
    budget = service.create("alice", 40, idempotency_key="own-boxes")
    runtime = _setup_runtime(service, budget.id, wait=30)
    box = runtime.reserve(_quote(450), operation_key="box", cost_kind="sandbox", role="runtime")
    runtime.pin(box.id, cent_units(box.max_cents))

    started = time.monotonic()
    with pytest.raises(AccountFundsError, match="cannot fund"):
        runtime.reserve(_quote(80), operation_key="call", cost_kind="model")
    assert time.monotonic() - started < 5


def test_setup_check_waits_for_funds_held_by_other_budgets(engine: Engine) -> None:
    """Another budget's coverage may settle, so a check blocked only by it waits."""
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 500
        session.commit()
    service = BudgetService(engine=engine)
    other = service.create("alice", 40, idempotency_key="other-work")
    _reserve(service, other.id, "other", cost_kind="sandbox", max_cents=450)
    budget = service.create("alice", 40, idempotency_key="check")
    runtime = _setup_runtime(service, budget.id, wait=0)

    with pytest.raises(UsagePendingError):
        runtime.reserve(_quote(80), operation_key="call", cost_kind="model")


def _pinned_box(runtime: BudgetRuntime, key: str, cents: int, *, work: bool = True, parked: bool = False) -> Any:
    """Reserve and pin one box, tagged by its key, the way a protected sandbox does.

    Args:
        runtime: The run's budget runtime.
        key: The box's operation key; its box tag is ``box_tag(key)``.
        cents: The box's coverage.
        work: False for a hold that runs no work, such as a snapshot.
        parked: True for a work box that waits for its next use, such as an
            idle repository scorer box between evaluations.

    Returns:
        The box's admitted reservation.
    """
    box = runtime.reserve(_quote(cents), operation_key=key, cost_kind="sandbox", role="runtime")
    runtime.pin(box.id, cent_units(box.max_cents), box=box_tag(key), work=work)
    if parked:
        runtime.park(box_tag(key))
    return box


def test_run_stops_at_once_when_only_its_own_boxes_hold_the_room(engine: Engine) -> None:
    """A run's open boxes stay open while it waits, so it stops at its limit instead of stalling (SKY-647)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 60, idempotency_key="run-own-boxes")
    service.attach_to_job(budget.id, "alice", "own-boxes-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=5)
    _pinned_box(runtime, "box", 47)

    started = time.monotonic()
    with pytest.raises(BudgetReached, match=r"needs up to \$0\.20, but this run's sandboxes hold \$0\.47"):
        runtime.reserve(_quote(20), operation_key="call", cost_kind="model", box=box_tag("box"))
    assert time.monotonic() - started < 5
    assert service.get(budget.id, "alice").blocked_reason == "budget_reached"
    assert service.get(budget.id, "alice").reserved_cents == 47


def test_run_lane_waits_for_a_new_box_while_another_box_runs(engine: Engine) -> None:
    """A new box's reservation is no box's work, so it waits for the running box to close."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-new-box")
    service.attach_to_job(budget.id, "alice", "new-box-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=10)
    box_b = _pinned_box(runtime, "box-b", 40)

    with ThreadPoolExecutor(max_workers=1) as pool:
        lane_a = pool.submit(runtime.reserve, _quote(15), operation_key="box-a", cost_kind="sandbox", role="runtime")
        time.sleep(0.5)
        assert not lane_a.done()
        service.mark_dispatched(box_b.id, "alice")
        service.settle(box_b.id, "alice", evidence_key="box-b-usage", actual_cents=1, evidence={"usage": "box-b"})
        runtime.unpin(box_b.id)
        box_a = lane_a.result(timeout=5)

    assert box_a.max_cents == 15
    assert service.get(budget.id, "alice").blocked_reason is None


def test_run_waits_while_one_box_has_two_waiting_calls_and_another_box_runs(engine: Engine) -> None:
    """Two waiting calls in one box are one box's work; the other box can still close and make room."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-two-calls")
    service.attach_to_job(budget.id, "alice", "two-calls-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=10)
    _pinned_box(runtime, "box-a", 20)
    box_b = _pinned_box(runtime, "box-b", 21)

    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [
            pool.submit(runtime.reserve, _quote(10), operation_key=key, cost_kind="model", box=box_tag("box-a"))
            for key in ("call-1", "call-2")
        ]
        time.sleep(0.5)
        assert not any(call.done() for call in calls)
        service.mark_dispatched(box_b.id, "alice")
        service.settle(box_b.id, "alice", evidence_key="box-b-usage", actual_cents=1, evidence={"usage": "box-b"})
        runtime.unpin(box_b.id)
        admitted = [call.result(timeout=5) for call in calls]

    assert [call.max_cents for call in admitted] == [10, 10]
    assert service.get(budget.id, "alice").blocked_reason is None


def test_run_stops_at_once_when_every_box_waits(engine: Engine) -> None:
    """Two boxes that each wait on their own call while they hold the room stop the run instead of stalling."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-all-wait")
    service.attach_to_job(budget.id, "alice", "all-wait-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=30)
    for key in ("box-a", "box-b"):
        _pinned_box(runtime, key, 20)

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        lane_a = pool.submit(
            runtime.reserve, _quote(15), operation_key="call-a", cost_kind="model", box=box_tag("box-a")
        )
        time.sleep(0.5)
        assert not lane_a.done()
        with pytest.raises(BudgetReached):
            runtime.reserve(_quote(15), operation_key="call-b", cost_kind="model", box=box_tag("box-b"))
        with pytest.raises(BudgetReached):
            lane_a.result(timeout=5)
    assert time.monotonic() - started < 10
    assert service.get(budget.id, "alice").blocked_reason == "budget_reached"


def test_run_stops_at_once_when_a_snapshot_hold_and_a_waiting_box_hold_the_room(engine: Engine) -> None:
    """A snapshot hold runs no work, so the one box that waits on its call is the last box that could end."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-snapshot")
    service.attach_to_job(budget.id, "alice", "snapshot-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=30)
    _pinned_box(runtime, "box:snapshot", 20, work=False)
    _pinned_box(runtime, "box", 20)

    started = time.monotonic()
    with pytest.raises(BudgetReached, match=r"needs up to \$0\.15, but this run's sandboxes hold \$0\.40"):
        runtime.reserve(_quote(15), operation_key="call", cost_kind="model", box=box_tag("box"))
    assert time.monotonic() - started < 5
    assert service.get(budget.id, "alice").blocked_reason == "budget_reached"


def test_repo_run_stops_at_once_when_the_guest_waits_and_the_scorer_box_is_idle(engine: Engine) -> None:
    """A parked repository scorer box cannot end and free room while the guest waits."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-idle-scorer")
    service.attach_to_job(budget.id, "alice", "idle-scorer-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=30)
    _pinned_box(runtime, "repo-scorer:owner", 20, parked=True)
    _pinned_box(runtime, "sandbox:dspy:artifact", 20)

    started = time.monotonic()
    with pytest.raises(BudgetReached, match=r"needs up to \$0\.15, but this run's sandboxes hold \$0\.40"):
        runtime.reserve(_quote(15), operation_key="proposer", cost_kind="model", box=box_tag("sandbox:dspy:artifact"))
    assert time.monotonic() - started < 5
    assert service.get(budget.id, "alice").blocked_reason == "budget_reached"


def test_repo_run_waits_while_the_scorer_box_is_in_use(engine: Engine) -> None:
    """A scorer box that is not parked can still end, so the guest's call waits for it."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-busy-scorer")
    service.attach_to_job(budget.id, "alice", "busy-scorer-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=1)
    _pinned_box(runtime, "repo-scorer:owner", 20)
    _pinned_box(runtime, "sandbox:dspy:artifact", 20)

    with pytest.raises(UsagePendingError):
        runtime.reserve(_quote(15), operation_key="proposer", cost_kind="model", box=box_tag("sandbox:dspy:artifact"))
    assert service.get(budget.id, "alice").blocked_reason is None


def test_a_closing_box_that_is_not_parked_frees_room_for_a_waiting_call(engine: Engine) -> None:
    """A box between commands or in its stop counts as working until its unpin, so the call waits for it.

    Round 11 probe: a box that ran no command while it closed made the run
    stop with budget_reached at once, though its unpin made room.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-closing-box")
    service.attach_to_job(budget.id, "alice", "closing-box-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=10)
    _pinned_box(runtime, "sandbox:dspy:artifact", 20)
    closing = _pinned_box(runtime, "sandbox:case-2", 20)

    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(
            runtime.reserve,
            _quote(15),
            operation_key="proposer",
            cost_kind="model",
            box=box_tag("sandbox:dspy:artifact"),
        )
        time.sleep(1.5)
        assert not call.done()
        service.mark_dispatched(closing.id, "alice")
        service.settle(closing.id, "alice", evidence_key="case-2-usage", actual_cents=1, evidence={"usage": "c2"})
        runtime.unpin(closing.id)
        admitted = call.result(timeout=5)

    assert admitted.max_cents == 15
    assert service.get(budget.id, "alice").blocked_reason is None


def test_an_unparked_scorer_box_counts_as_working_again(engine: Engine) -> None:
    """A scorer box that the next evaluation unparks can end again, so the guest's call waits for it."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-unparked-scorer")
    service.attach_to_job(budget.id, "alice", "unparked-scorer-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=1)
    _pinned_box(runtime, "repo-scorer:owner", 20, parked=True)
    _pinned_box(runtime, "sandbox:dspy:artifact", 20)
    runtime.unpark(box_tag("repo-scorer:owner"))

    with pytest.raises(UsagePendingError):
        runtime.reserve(_quote(15), operation_key="proposer", cost_kind="model", box=box_tag("sandbox:dspy:artifact"))
    assert service.get(budget.id, "alice").blocked_reason is None


def test_run_stops_at_once_when_only_a_snapshot_hold_holds_the_room(engine: Engine) -> None:
    """With no pinned work box, only run-long holds remain, and they never end during the run."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-only-snapshot")
    service.attach_to_job(budget.id, "alice", "only-snapshot-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=30)
    _pinned_box(runtime, "box:snapshot", 40, work=False)

    started = time.monotonic()
    with pytest.raises(BudgetReached):
        runtime.reserve(_quote(15), operation_key="call", cost_kind="model")
    assert time.monotonic() - started < 5
    assert service.get(budget.id, "alice").blocked_reason == "budget_reached"


def test_run_stops_at_once_when_an_engine_box_waits_on_a_scorer_box_that_waits(engine: Engine) -> None:
    """A native engine box waits on its evaluator, whose scorer box waits for room, so no box can end."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-engine-scorer")
    service.attach_to_job(budget.id, "alice", "engine-scorer-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=30)
    _pinned_box(runtime, "engine", 20)
    _pinned_box(runtime, "scorer", 20)

    started = time.monotonic()
    with pytest.raises(BudgetReached, match=r"needs up to \$0\.15, but this run's sandboxes hold \$0\.40"):
        runtime.reserve(
            _quote(15), operation_key="call", cost_kind="model", box=box_tag("scorer"), for_box=box_tag("engine")
        )
    assert time.monotonic() - started < 5
    assert service.get(budget.id, "alice").blocked_reason == "budget_reached"


def test_run_waits_while_an_engine_box_has_a_scorer_box_that_still_runs(engine: Engine) -> None:
    """A scorer box that runs can still end and make room, so the engine's other evaluation waits for it."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-engine-running")
    service.attach_to_job(budget.id, "alice", "engine-running-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=10)
    _pinned_box(runtime, "engine", 15)
    running = _pinned_box(runtime, "scorer-1", 15)
    _pinned_box(runtime, "scorer-2", 10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(
            runtime.reserve,
            _quote(15),
            operation_key="call",
            cost_kind="model",
            box=box_tag("scorer-2"),
            for_box=box_tag("engine"),
        )
        time.sleep(0.5)
        assert not call.done()
        service.mark_dispatched(running.id, "alice")
        service.settle(running.id, "alice", evidence_key="scorer-1-usage", actual_cents=1, evidence={"usage": "s1"})
        runtime.unpin(running.id)
        admitted = call.result(timeout=5)

    assert admitted.max_cents == 15
    assert service.get(budget.id, "alice").blocked_reason is None


@pytest.mark.parametrize(
    ("box", "for_box"),
    [(None, None), ("0123456789abcdef0123456789abcdef", None), (None, box_tag("box"))],
    ids=["no-box", "unknown-box", "for-box-only"],
)
def test_a_call_with_no_box_or_an_unknown_box_is_never_waiting_work(
    engine: Engine, box: str | None, for_box: str | None
) -> None:
    """A call without a box tag, or with a forged tag that names no pinned box, never stops the run early."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-forged")
    service.attach_to_job(budget.id, "alice", "forged-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=1)
    _pinned_box(runtime, "box", 40)

    with ThreadPoolExecutor(max_workers=1) as pool:
        forged = pool.submit(
            runtime.reserve, _quote(15), operation_key="call-1", cost_kind="model", box=box, for_box=for_box
        )
        time.sleep(0.2)
        with pytest.raises(UsagePendingError):
            runtime.reserve(_quote(15), operation_key="call-2", cost_kind="model", box=box, for_box=for_box)
        with pytest.raises(UsagePendingError):
            forged.result(timeout=5)
    assert service.get(budget.id, "alice").blocked_reason is None


def test_run_waits_for_room_held_by_unpinned_work(engine: Engine) -> None:
    """In-flight work that is not an open box settles soon, so the run still waits for it."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 60, idempotency_key="run-other-work")
    service.attach_to_job(budget.id, "alice", "other-work-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=0)
    _pinned_box(runtime, "box", 20)
    runtime.reserve(_quote(30), operation_key="other-call", cost_kind="model")

    with pytest.raises(UsagePendingError):
        runtime.reserve(_quote(20), operation_key="call", cost_kind="model", box=box_tag("box"))
    assert service.get(budget.id, "alice").blocked_reason is None


def test_a_call_that_fits_after_unpinned_work_settles_does_not_count_as_waiting(engine: Engine) -> None:
    """A box whose call fits once unpinned work settles can still end, so the other box's call waits (SKY-647)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-fits-later")
    service.attach_to_job(budget.id, "alice", "fits-later-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=3)
    _pinned_box(runtime, "box-a", 20)
    _pinned_box(runtime, "box-b", 17)
    unpinned = runtime.reserve(_quote(5), operation_key="unpinned-call", cost_kind="model")

    with ThreadPoolExecutor(max_workers=2) as pool:
        call_b = pool.submit(
            runtime.reserve, _quote(10), operation_key="call-b", cost_kind="model", box=box_tag("box-b")
        )
        time.sleep(0.5)
        call_a = pool.submit(
            runtime.reserve, _quote(20), operation_key="call-a", cost_kind="model", box=box_tag("box-a")
        )
        time.sleep(0.5)
        assert not call_b.done()
        assert not call_a.done()
        service.mark_dispatched(unpinned.id, "alice")
        service.settle(unpinned.id, "alice", evidence_key="unpinned-usage", actual_cents=1, evidence={"usage": "u"})
        assert call_b.result(timeout=5).max_cents == 10
        with pytest.raises(UsagePendingError):
            call_a.result(timeout=10)

    assert service.get(budget.id, "alice").blocked_reason is None


def test_a_call_does_not_count_as_waiting_while_it_retries(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A retry may be admitted, so its box can still end while the retry runs (SKY-647)."""
    service = BudgetService(engine=engine)
    budget = service.create("alice", 50, idempotency_key="run-retry-count")
    service.attach_to_job(budget.id, "alice", "retry-count-job", expected_revision=budget.revision)
    runtime = _setup_runtime(service, budget.id, phase="run", wait=10)
    _pinned_box(runtime, "box-a", 20)
    box_b = _pinned_box(runtime, "box-b", 20)
    seen: list[dict[str, int]] = []
    reserve = service.reserve

    def recording_reserve(*args: Any, **kwargs: Any) -> Any:
        """Record the waiting counts that each attempt of the box-a call sees.

        Args:
            *args: Positional arguments of ``BudgetService.reserve``.
            **kwargs: Keyword arguments of ``BudgetService.reserve``.

        Returns:
            The result of ``BudgetService.reserve``.
        """
        if "call-a" in kwargs["operation_key"]:
            seen.append(dict(runtime._waiting))
        return reserve(*args, **kwargs)

    monkeypatch.setattr(service, "reserve", recording_reserve)
    with ThreadPoolExecutor(max_workers=1) as pool:
        call_a = pool.submit(
            runtime.reserve, _quote(15), operation_key="call-a", cost_kind="model", box=box_tag("box-a")
        )
        time.sleep(1.5)
        assert not call_a.done()
        assert runtime._waiting == {box_tag("box-a"): 1}
        service.mark_dispatched(box_b.id, "alice")
        service.settle(box_b.id, "alice", evidence_key="box-b-usage", actual_cents=1, evidence={"usage": "box-b"})
        runtime.unpin(box_b.id)
        assert call_a.result(timeout=5).max_cents == 15

    assert len(seen) >= 2
    assert all(waiting == {} for waiting in seen)
    assert runtime._waiting == {}


def _settled_run_call(service: BudgetService, budget_id: str, key: str, cents: int, generation: int = 0) -> None:
    """Reserve, dispatch, and settle one run-phase model call.

    Args:
        service: Budget service under test.
        budget_id: Attached run envelope.
        key: Operation identity.
        cents: Actual charge.
        generation: Execution generation of the call.
    """
    operation = _reserve(service, budget_id, key, phase="run", generation=generation, max_cents=cents)
    service.mark_dispatched(operation.id, "alice")
    service.settle(operation.id, "alice", evidence_key=f"{key}-usage", actual_cents=cents, evidence={"usage": key})


def _interrupted_run(engine: Engine, *, grant: int = 0) -> tuple[BudgetService, Any, datetime]:
    """Bill one call before a checkpoint and two after it, then fence the interrupted generation.

    Args:
        engine: Private funded ledger database.
        grant: Grant cents alice holds before the run.

    Returns:
        The service, the fenced budget, and the checkpoint time.
    """
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").grant_remaining = grant
        session.commit()
    service = BudgetService(engine=engine)
    budget = service.create("alice", 40, idempotency_key=f"restart-{grant}")
    service.attach_to_job(budget.id, "alice", "restart-job", expected_revision=budget.revision)
    _settled_run_call(service, budget.id, "kept", 2)
    time.sleep(0.01)
    checkpoint = datetime.now(UTC)
    time.sleep(0.01)
    _settled_run_call(service, budget.id, "lost-a", 3)
    _settled_run_call(service, budget.id, "lost-b", 4)
    return service, service.fence_generation(budget.id, "alice", expected_generation=0), checkpoint


def test_restart_waiver_returns_only_work_after_the_checkpoint(engine: Engine) -> None:
    """Credit the repeated leg back once, and let the resumed run bill its redo in full."""
    service, budget, checkpoint = _interrupted_run(engine)
    assert _balance(engine) == 41

    waived = service.waive_interrupted_work(budget.id, "alice", generation=0, settled_after=checkpoint)
    again = service.waive_interrupted_work(budget.id, "alice", generation=0, settled_after=checkpoint)
    _settled_run_call(service, budget.id, "redo", 7, generation=1)

    assert waived.billed_cents == again.billed_cents == 2
    assert waived.available_cents == 38
    assert _balance(engine) == 50 - 2 - 7
    with Session(engine) as session:
        rows = session.scalars(
            select(WalletLedgerModel).where(WalletLedgerModel.settlement_key == f"restart:{budget.id}:g0")
        ).all()
    assert [(row.delta_cents, row.from_grant_cents) for row in rows] == [(7, 0)]


def test_restart_waiver_without_checkpoint_returns_the_whole_generation(engine: Engine) -> None:
    """A run that starts again repeats every call of the interrupted generation."""
    service, budget, _ = _interrupted_run(engine)

    waived = service.waive_interrupted_work(budget.id, "alice", generation=0, settled_after=None)

    assert waived.billed_cents == 0
    assert _balance(engine) == 50


def test_restart_waiver_keeps_the_setup_charge(engine: Engine) -> None:
    """A restart repeats run work only; the setup check before the run stays paid."""
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").grant_remaining = 4
        session.commit()
    service = BudgetService(engine=engine)
    budget = service.create("alice", 40, idempotency_key="restart-setup")
    setup = _reserve(service, budget.id, "setup-check", max_cents=3)
    service.mark_dispatched(setup.id, "alice")
    service.settle(setup.id, "alice", evidence_key="setup-usage", actual_cents=3, evidence={"usage": "setup"})
    service.attach_to_job(budget.id, "alice", "restart-job", expected_revision=service.get(budget.id, "alice").revision)
    _settled_run_call(service, budget.id, "lost", 5)
    fenced = service.fence_generation(budget.id, "alice", expected_generation=0)

    waived = service.waive_interrupted_work(fenced.id, "alice", generation=0, settled_after=None)

    assert waived.billed_cents == 3
    # Only run work counts against the limit, so the waiver gives back the whole limit (SKY-925).
    assert waived.available_cents == 40
    with Session(engine) as session:
        wallet = session.get(BillingCustomerModel, "alice")
        assert (wallet.grant_remaining, wallet.balance_cents) == (1, 50)


def test_restart_waiver_returns_grant_cents_to_the_grant(engine: Engine) -> None:
    """A waiver never turns grant cents into paid balance."""
    service, budget, checkpoint = _interrupted_run(engine, grant=4)
    with Session(engine) as session:
        wallet = session.get(BillingCustomerModel, "alice")
        assert (wallet.grant_remaining, wallet.balance_cents) == (0, 45)

    service.waive_interrupted_work(budget.id, "alice", generation=0, settled_after=checkpoint)

    with Session(engine) as session:
        wallet = session.get(BillingCustomerModel, "alice")
        assert (wallet.grant_remaining, wallet.balance_cents) == (2, 50)


def test_a_lease_slice_settles_each_step_once_by_its_step_id(engine: Engine) -> None:
    """An agent lease settles cumulative spend under each step id; a replayed step adds nothing (SKY-717).

    Args:
        engine: Private funded ledger database.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", 20, idempotency_key="workspace")
    service.attach_to_job(budget.id, "alice", "run-1", expected_revision=budget.revision)
    (lease,) = service.reserve_lease(
        budget.id,
        "alice",
        lease_key="run-1:g0:lease-0",
        slices=1,
        generation=0,
        phase="run",
        cost_kind="agent_lease",
        request_fingerprint="run-1:g0:lease-0",
        price_snapshot={"version": "agent-lease-v1"},
        max_cents=4,
    )
    service.mark_dispatched(lease.id, "alice")
    for step_id, cumulative in (("run-1:a:0", "1.5"), ("run-1:a:1", "2.5"), ("run-1:a:0", "1.5")):
        service.settle(
            lease.id, "alice", evidence_key=step_id, actual_cents=cumulative, evidence={"step_id": step_id}, final=False
        )
    with pytest.raises(BudgetConflictError):
        service.settle(
            lease.id, "alice", evidence_key="run-1:a:1", actual_cents=3, evidence={"step_id": "run-1:a:1"}, final=False
        )
    assert service.get(budget.id, "alice").reserved_cents == Decimal("1.5")

    closed = service.settle(lease.id, "alice", evidence_key="close", actual_cents="2.5", evidence={}, final=True)

    assert (closed.state, closed.actual_cents) == ("settled", Decimal("2.5"))
    assert (closed.budget.run_spent_cents, closed.budget.reserved_cents, closed.budget.billed_cents) == (
        Decimal("2.5"),
        Decimal(0),
        3,
    )
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ExecutionUsageEvidenceModel)) == 3
        assert session.get(BillingCustomerModel, "alice").balance_cents == 47


def _fail_stop_admission(service: BudgetService, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the service's admission stop fail, as on a short database error.

    Args:
        service: The budget service to patch.
        monkeypatch: Patches ``stop_admission``.
    """

    def failing_stop(*args: Any, **kwargs: Any) -> None:
        """Fail the stop.

        Args:
            *args: Positional arguments of ``BudgetService.stop_admission``.
            **kwargs: Keyword arguments of ``BudgetService.stop_admission``.

        Raises:
            RuntimeError: Always.
        """
        del args, kwargs
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(service, "stop_admission", failing_stop)


def test_a_wait_refusal_trips_the_latch_when_stop_admission_fails(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the run's own waiting boxes hold the room; a failed admission stop still stops the run (SKY-1110)."""
    service = BudgetService(engine=engine)
    budget = _attached(service, 60, "wait-stop-fails")
    runtime = _setup_runtime(service, budget.id, phase="run", wait=5)
    _pinned_box(runtime, "box", 47)
    _fail_stop_admission(service, monkeypatch)

    with pytest.raises(RuntimeError, match="database unavailable"):
        runtime.reserve(_quote(20), operation_key="call", cost_kind="model", box=box_tag("box"))
    with pytest.raises(BudgetReached, match=r"needs up to \$0\.20"):
        runtime.stop.check()


def test_a_budget_refusal_trips_the_latch_when_stop_admission_fails(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call above the limit stops the run even when the admission stop fails (SKY-1110)."""
    service = BudgetService(engine=engine)
    budget = _attached(service, 20, "refusal-stop-fails")
    runtime = _setup_runtime(service, budget.id, phase="run", wait=0)
    _fail_stop_admission(service, monkeypatch)

    with pytest.raises(RuntimeError, match="database unavailable"):
        runtime.reserve(_quote(30), operation_key="call", cost_kind="model")
    with pytest.raises(BudgetReached):
        runtime.stop.check()


def test_an_extension_refusal_trips_the_latch_when_stop_admission_fails(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sandbox extension the budget cannot pay stops the run even when the admission stop fails (SKY-1110)."""
    service = BudgetService(engine=engine)
    budget = _attached(service, 20, "extend-stop-fails")
    runtime = _setup_runtime(service, budget.id, phase="run", wait=0)
    box = runtime.reserve(_quote(10), operation_key="box", cost_kind="sandbox", role="runtime")
    _fail_stop_admission(service, monkeypatch)

    def refusing_extension(*args: Any, **kwargs: Any) -> None:
        """Refuse the extension, as a budget with no room left does.

        Args:
            *args: Positional arguments of ``BudgetService.extend_coverage``.
            **kwargs: Keyword arguments of ``BudgetService.extend_coverage``.

        Raises:
            BudgetInsufficientError: Always.
        """
        del args, kwargs
        raise BudgetInsufficientError("The budget cannot pay for the extension.")

    monkeypatch.setattr(service, "extend_coverage", refusing_extension)

    with pytest.raises(RuntimeError, match="database unavailable"):
        runtime.extend(box.id, _quote(50), evidence_key="grow", evidence={}, deadline=time.monotonic())
    with pytest.raises(BudgetReached, match="cannot pay for the extension"):
        runtime.stop.check()
