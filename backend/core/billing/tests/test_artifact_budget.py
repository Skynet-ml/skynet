"""Tests for the budget of each artifact and its protected model calls (SKY-1050).

The tests run the real budget ledger, pricing and dispatch on a private
SQLite file. Only the provider network is a mock transport.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from core.billing import artifact_budget
from core.billing.artifact_budget import (
    BudgetNeededError,
    CapReachedError,
    ModelRoute,
    call_model,
    estimate,
    set_cap,
)
from core.billing.budgets import AccountFundsError, BudgetConflictError, BudgetService
from core.billing.model_reconciliation import OpenRouterUsageReconciler
from core.billing.operation_pricing import ChargePolicy
from core.billing.runtime import UsagePendingError
from core.billing.tests.test_protected_dispatch import CATALOG
from core.config import settings
from core.storage.artifacts import ArtifactStore
from core.storage.models import (
    AgentConversationModel,
    Base,
    BillingCustomerModel,
    ExecutionOperationModel,
    WalletLedgerModel,
)

MODEL = "fixture/text"
MANAGED = ModelRoute(api_key="synthetic-platform-key", policy=ChargePolicy("managed_model"), data_policy=None)


@pytest.fixture(autouse=True)
def _at_cost_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the usage markup to 1.0 so the tests check the arithmetic, not the pricing policy."""
    monkeypatch.setattr(settings, "usage_markup", 1.0)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Yield a private database with a funded account and one chat.

    Args:
        tmp_path: The test's folder.

    Yields:
        The engine.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'artifact-budget.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=100, grant_remaining=0)
        )
        session.add(AgentConversationModel(id="chat-a", username="alice", title="t"))
        session.commit()
    yield engine
    engine.dispose()


class Provider:
    """A mock provider that serves the price catalog and answers each call with a fixed cost."""

    def __init__(self) -> None:
        """Start with no recorded calls."""
        self.calls: list[httpx.Request] = []
        self.gets = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request.

        Args:
            request: The request.

        Returns:
            The catalog for a GET, or a chat answer that reports its cost.
        """
        if request.method == "GET":
            self.gets += 1
            return httpx.Response(200, json={"data": CATALOG})
        self.calls.append(request)
        return httpx.Response(
            200,
            json={
                "id": "gen-synthetic",
                "model": MODEL,
                "choices": [{"message": {"role": "assistant", "content": "spam"}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 2, "cost": "0.004"},
            },
        )

    def client(self) -> httpx.Client:
        """Build a client that sends to this provider.

        Returns:
            The client.
        """
        return httpx.Client(transport=httpx.MockTransport(self), trust_env=False)


def _artifact(engine: Engine) -> str:
    """Create one artifact of alice's.

    Args:
        engine: The database.

    Returns:
        The artifact id.
    """
    return ArtifactStore(engine).create("alice", conversation_id="chat-a", kind="html", title="t", content="<p>").id


def _call(
    engine: Engine, provider: Provider, artifact_id: str, route: ModelRoute = MANAGED
) -> artifact_budget.ModelAnswer:
    """Run one call of the artifact.

    Args:
        engine: The database.
        provider: The mock provider.
        artifact_id: The artifact.
        route: The caller's route.

    Returns:
        The answer.
    """
    record = ArtifactStore(engine).get("alice", artifact_id)
    with provider.client() as client:
        return call_model(
            BudgetService(engine=engine),
            username="alice",
            budget_id=record.budget_id,
            route=route,
            model=MODEL,
            prompt="label this",
            max_tokens=100,
            client=client,
        )


def test_a_new_artifact_needs_a_budget_before_its_first_call(engine: Engine) -> None:
    """The first call asks for a budget and sends nothing to the provider."""
    provider = Provider()
    artifact_id = _artifact(engine)
    with pytest.raises(BudgetNeededError):
        _call(engine, provider, artifact_id)
    assert (provider.calls, provider.gets) == ([], 0)


def test_a_call_after_the_cap_is_set_reserves_settles_and_meters(engine: Engine) -> None:
    """After the cap is set, the call runs once through the dispatch and its cost counts against the cap."""
    provider = Provider()
    artifact_id = _artifact(engine)
    state = set_cap(BudgetService(engine=engine), ArtifactStore(engine), "alice", artifact_id, 500)
    assert (state.cap_cents, state.spent_cents) == (500, 0)
    record = ArtifactStore(engine).get("alice", artifact_id)
    assert (record.budget_cap_cents, record.budget_id is not None) == (500, True)

    answer = _call(engine, provider, artifact_id)

    assert answer.text == "spam"
    assert len(provider.calls) == 1
    assert json.loads(provider.calls[0].content)["max_tokens"] == 100
    assert answer.state.cap_cents == 500
    assert answer.state.spent_cents == 1
    snapshot = BudgetService(engine=engine).get(record.budget_id, "alice")
    assert snapshot.username == "alice"
    assert snapshot.limit_spent_cents > 0
    assert snapshot.state == "open"
    with Session(engine) as session:
        operation = session.scalar(select(ExecutionOperationModel))
        assert operation is not None
        assert operation.state == "settled"
        assert operation.budget_id == record.budget_id


def test_a_call_shows_in_the_wallet_as_artifact_ai_help(engine: Engine) -> None:
    """The wallet names an artifact's model spend, not "Optimization setup: model" (SKY-1073)."""
    artifact_id = _artifact(engine)
    set_cap(BudgetService(engine=engine), ArtifactStore(engine), "alice", artifact_id, 500)

    _call(engine, Provider(), artifact_id)

    with Session(engine) as session:
        descriptions = session.scalars(select(WalletLedgerModel.description)).all()
    assert descriptions == ["Artifact: AI help"]


def test_a_call_that_settles_later_shows_in_the_wallet_as_artifact_ai_help(engine: Engine) -> None:
    """A call with no usage in its answer settles from reconciliation under the same wallet text (SKY-1073)."""
    artifact_id = _artifact(engine)
    set_cap(BudgetService(engine=engine), ArtifactStore(engine), "alice", artifact_id, 500)
    confirmed = False

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer the call with no cost, and the generation lookup with the final cost once it is confirmed."""
        if request.url.path.endswith("/endpoints"):
            return httpx.Response(200, json={"data": CATALOG})
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "id": "gen-later",
                    "model": MODEL,
                    "choices": [{"message": {"role": "assistant", "content": "spam"}}],
                },
            )
        if not confirmed:
            return httpx.Response(404)
        return httpx.Response(
            200, json={"data": {"id": "gen-later", "model": MODEL, "total_cost": "0.004", "is_byok": False}}
        )

    service = BudgetService(engine=engine)
    record = ArtifactStore(engine).get("alice", artifact_id)
    with httpx.Client(transport=httpx.MockTransport(provider), trust_env=False) as client:
        with pytest.raises(UsagePendingError):
            call_model(
                service,
                username="alice",
                budget_id=record.budget_id,
                route=MANAGED,
                model=MODEL,
                prompt="label this",
                max_tokens=16,
                client=client,
            )
        with Session(engine) as session:
            operation_id = session.scalar(select(ExecutionOperationModel.id))
        reconciler = OpenRouterUsageReconciler(service, lambda owner, digest: MANAGED.api_key)
        confirmed = True
        assert reconciler.reconcile(operation_id, "alice", client=client).state == "settled"

    with Session(engine) as session:
        descriptions = session.scalars(select(WalletLedgerModel.description)).all()
    assert descriptions == ["Artifact: AI help"]


def test_a_call_that_does_not_fit_the_cap_stops_with_the_spend(engine: Engine) -> None:
    """A cap below the call's maximum stops the call before the provider sees it."""
    provider = Provider()
    artifact_id = _artifact(engine)
    set_cap(BudgetService(engine=engine), ArtifactStore(engine), "alice", artifact_id, 1)
    with pytest.raises(CapReachedError) as caught:
        _call(engine, provider, artifact_id)
    assert (caught.value.spent_cents, caught.value.cap_cents) == (0, 1)
    assert provider.calls == []


def test_raising_the_cap_keeps_the_budget_and_lets_the_call_run(engine: Engine) -> None:
    """A raise changes the total of the same budget; the next call runs with no new question."""
    provider = Provider()
    artifact_id = _artifact(engine)
    service, store = BudgetService(engine=engine), ArtifactStore(engine)
    set_cap(service, store, "alice", artifact_id, 1)
    first = store.get("alice", artifact_id).budget_id
    with pytest.raises(CapReachedError):
        _call(engine, provider, artifact_id)

    raised = set_cap(service, store, "alice", artifact_id, 501)

    assert raised.cap_cents == 501
    record = store.get("alice", artifact_id)
    assert (record.budget_id, record.budget_cap_cents) == (first, 501)
    assert _call(engine, provider, artifact_id).text == "spam"


def test_setting_the_same_cap_again_changes_nothing(engine: Engine) -> None:
    """A retry of the same cap keeps one budget at one revision."""
    artifact_id = _artifact(engine)
    service, store = BudgetService(engine=engine), ArtifactStore(engine)
    set_cap(service, store, "alice", artifact_id, 500)
    budget_id = store.get("alice", artifact_id).budget_id
    revision = service.get(budget_id, "alice").revision
    set_cap(service, store, "alice", artifact_id, 500)
    assert store.get("alice", artifact_id).budget_id == budget_id
    assert service.get(budget_id, "alice").revision == revision


def test_an_empty_wallet_gets_the_no_credit_error(engine: Engine) -> None:
    """With no funds, the cap cannot be set, and a call on a set cap stops before the provider."""
    provider = Provider()
    artifact_id = _artifact(engine)
    service, store = BudgetService(engine=engine), ArtifactStore(engine)
    set_cap(service, store, "alice", artifact_id, 500)
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 0
        session.commit()
    with pytest.raises(AccountFundsError):
        _call(engine, provider, artifact_id)
    other = _artifact(engine)
    with pytest.raises(AccountFundsError):
        set_cap(service, store, "alice", other, 500)
    assert provider.calls == []


def test_a_byok_call_has_no_skynet_model_fee(engine: Engine) -> None:
    """A BYOK call runs on the caller's key and spends nothing from the cap."""
    provider = Provider()
    artifact_id = _artifact(engine)
    set_cap(BudgetService(engine=engine), ArtifactStore(engine), "alice", artifact_id, 1)
    route = ModelRoute(api_key="own-key", policy=ChargePolicy("byok_model"), data_policy=None)

    answer = _call(engine, provider, artifact_id, route)

    assert answer.text == "spam"
    assert provider.calls[0].headers["authorization"] == "Bearer own-key"
    assert answer.state.spent_cents == 0


def test_the_estimate_reads_prices_and_makes_no_paid_call() -> None:
    """The estimate reads the free catalog only, and its range grows with the rows."""
    provider = Provider()
    with provider.client() as client:
        one = estimate(route=MANAGED, model=MODEL, prompt="label this", max_tokens=100, rows=1, client=client)
        many = estimate(route=MANAGED, model=MODEL, prompt="label this", max_tokens=100, rows=100, client=client)
    assert provider.calls == []
    assert provider.gets == 2
    assert one.byok is False
    assert 0 <= one.low_cents <= one.high_cents
    assert one.high_cents >= 1
    # One call rounds up to a whole cent; a hundred calls round once.
    assert (one.high_cents - 1) * 100 <= many.high_cents <= one.high_cents * 100
    assert many.low_cents <= many.high_cents


def test_a_byok_estimate_is_free_and_reads_nothing() -> None:
    """A BYOK estimate costs nothing in Skynet fees and needs no catalog read."""
    provider = Provider()
    route = ModelRoute(api_key="own-key", policy=ChargePolicy("byok_model"), data_policy=None)
    with provider.client() as client:
        result = estimate(route=route, model=MODEL, prompt="x", max_tokens=100, rows=10, client=client)
    assert (result.low_cents, result.high_cents, result.byok) == (0, 0, True)
    assert (provider.calls, provider.gets) == ([], 0)


def test_a_byok_cap_limits_only_skynet_spend(engine: Engine) -> None:
    """A BYOK call reserves and settles nothing, so a 1-cent cap never stops it (SKY-1050 BYOK rule).

    The cap is a Skynet budget. The provider bills the user's own key
    directly, as in runs, so the cap does not limit that spend.
    """
    provider = Provider()
    artifact_id = _artifact(engine)
    set_cap(BudgetService(engine=engine), ArtifactStore(engine), "alice", artifact_id, 1)
    route = ModelRoute(api_key="own-key", policy=ChargePolicy("byok_model"), data_policy=None)

    answers = [_call(engine, provider, artifact_id, route) for _ in range(3)]

    assert [answer.text for answer in answers] == ["spam"] * 3
    assert len(provider.calls) == 3
    assert {(answer.state.cap_cents, answer.state.spent_cents) for answer in answers} == {(1, 0)}


def test_has_funds_matches_the_wallet(engine: Engine) -> None:
    """A funded wallet has funds; an empty wallet has none."""
    assert artifact_budget.has_funds(engine, "alice") is True
    with Session(engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 0
        session.commit()
    assert artifact_budget.has_funds(engine, "alice") is False


def test_the_artifact_keeps_the_ledger_cap_after_a_concurrent_change(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When another request changes the total at the same time, the row keeps the ledger's total."""
    artifact_id = _artifact(engine)
    service, store = BudgetService(engine=engine), ArtifactStore(engine)
    set_cap(service, store, "alice", artifact_id, 500)
    update_total = service.update_total

    def concurrent(budget_id: str, username: str, total: int, *, expected_revision: int) -> object:
        """Apply the request, then a second request's cap of 1000 that lands just after it."""
        snapshot = update_total(budget_id, username, total, expected_revision=expected_revision)
        return update_total(budget_id, username, 1000, expected_revision=snapshot.revision)

    monkeypatch.setattr(service, "update_total", concurrent)
    state = set_cap(service, store, "alice", artifact_id, 700)

    assert state.cap_cents == 1000
    assert store.get("alice", artifact_id).budget_cap_cents == 1000


def test_the_low_end_skips_an_endpoint_with_a_bad_price() -> None:
    """An extra endpoint with a negative prompt price does not fail the estimate."""
    bad = {**CATALOG["endpoints"][0], "tag": "fixture/fast", "pricing": {"prompt": "-1", "completion": "-1"}}
    catalog = {**CATALOG, "endpoints": [*CATALOG["endpoints"], bad]}

    def serve(request: httpx.Request) -> httpx.Response:
        """Serve the catalog with the bad endpoint.

        Args:
            request: The request.

        Returns:
            The catalog.
        """
        return httpx.Response(200, json={"data": catalog})

    with httpx.Client(transport=httpx.MockTransport(serve), trust_env=False) as client:
        result = estimate(route=MANAGED, model=MODEL, prompt="label this", max_tokens=100, rows=1, client=client)
    assert 0 <= result.low_cents <= result.high_cents


def test_has_funds_reads_an_unseeded_grant_as_the_wallet_lock_does(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wallet row with no seeded grant has the grant, as creating a budget finds."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_grant_cents", 500)
    with Session(engine) as session:
        wallet = session.get(BillingCustomerModel, "alice")
        wallet.balance_cents, wallet.grant_remaining = 0, None
        session.commit()
    assert artifact_budget.has_funds(engine, "alice") is True
    set_cap(BudgetService(engine=engine), ArtifactStore(engine), "alice", _artifact(engine), 500)


def test_a_budget_under_the_key_that_does_not_cap_every_call_is_refused(engine: Engine) -> None:
    """An uncapped budget that the owner made under the artifact's key cannot serve the artifact."""
    artifact_id = _artifact(engine)
    service = BudgetService(engine=engine)
    service.create("alice", 1, idempotency_key=f"artifact:{artifact_id}", uncapped=True, setup_in_total=True)
    with pytest.raises(BudgetConflictError):
        set_cap(service, ArtifactStore(engine), "alice", artifact_id, 1)
    assert ArtifactStore(engine).get("alice", artifact_id).budget_id is None


def test_a_stale_lower_cap_changes_nothing(engine: Engine) -> None:
    """A raise from an older card that asks for less than the current cap keeps the current cap."""
    artifact_id = _artifact(engine)
    service, store = BudgetService(engine=engine), ArtifactStore(engine)
    set_cap(service, store, "alice", artifact_id, 1500)
    state = set_cap(service, store, "alice", artifact_id, 1000)
    assert state.cap_cents == 1500
    assert service.get(store.get("alice", artifact_id).budget_id, "alice").total_cents == 1500
    assert store.get("alice", artifact_id).budget_cap_cents == 1500
