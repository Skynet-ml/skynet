"""Check Stripe events that arrive out of order with an account deletion or with their own top-up (SKY-1455).

Skipped unless ``APP_BUDGET_TEST_DB_URL`` points at Postgres: the unique
customer id, the row locks and the advisory lock need a real database. The
events are signed JSON bodies, so ``handle_webhook`` parses them as in
production. The accounts are deleted with the real ``delete_account``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, event, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.api.account_data_service import delete_account
from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.errors import DomainError
from core.api.routers.account_data import create_account_data_router
from core.billing import service as billing_service
from core.billing.service import StripeBillingService, local_customer_id
from core.config import app_env, settings
from core.storage.models import Base, BillingCustomerModel, BillingWebhookEventModel, UserModel, WalletLedgerModel

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_EMAIL = "owner@example.com"
_SECRET = "whsec_fixture"
_NOW = int(time.time())
_PAID_AT = _NOW - 3600


@pytest.fixture
def alert(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Configure the webhook, stub its outside calls and return the operator alert.

    Args:
        monkeypatch: Pytest patcher.

    Returns:
        The mock that replaces ``send_alert``.
    """
    monkeypatch.setattr(settings, "stripe_secret_key", SecretStr("sk_test_fixture"))
    monkeypatch.setattr(settings, "stripe_webhook_secret", SecretStr(_SECRET))
    monkeypatch.setattr(billing_service, "check_float", lambda *args, **kwargs: None)
    monkeypatch.setattr(billing_service, "record_server_event", MagicMock())
    mock = MagicMock()
    monkeypatch.setattr(billing_service, "send_alert", mock)
    return mock


@pytest.fixture
def database(alert: MagicMock) -> Iterator[Engine]:
    """Yield an engine on its own schema with every table.

    Args:
        alert: Fixture that stubs the outside calls of the webhook.

    Yields:
        Engine without any account.
    """
    assert TEST_DB_URL
    schema = f"paid_deletion_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public", "application_name": schema[:60]}
    )
    try:
        Base.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _deliver(engine: Engine, event_id: str, event_type: str, obj: dict[str, Any]) -> None:
    """Sign one event as Stripe does and send it through the production handler.

    Args:
        engine: Engine of the test schema.
        event_id: Stripe event id.
        event_type: Stripe event type.
        obj: The event's object.
    """
    body = json.dumps(
        {
            "id": event_id,
            "object": "event",
            "api_version": "2025-08-27.basil",
            "created": _NOW,
            "data": {"object": obj},
            "livemode": False,
            "pending_webhooks": 1,
            "type": event_type,
        }
    )
    stamp = int(time.time())
    digest = hmac.new(_SECRET.encode(), f"{stamp}.{body}".encode(), hashlib.sha256).hexdigest()
    StripeBillingService(engine=engine).handle_webhook(body.encode(), f"t={stamp},v1={digest}")


def _pay(
    engine: Engine,
    customer: str | None,
    event_id: str = "evt_pay",
    event_type: str = "checkout.session.completed",
    created: int = _PAID_AT,
) -> None:
    """Deliver a paid 500-cent Checkout Session of the test account.

    Args:
        engine: Engine of the test schema.
        customer: Stripe customer id; ``None`` for the Mac app's embedded form.
        event_id: Stripe event id.
        event_type: Stripe event type.
        created: Unix time when the session was opened.
    """
    metadata = {"username": _EMAIL, "pack_id": "starter", "cents": "500"}
    _deliver(
        engine,
        event_id,
        event_type,
        {
            "id": "cs_test_1",
            "object": "checkout.session",
            "amount_subtotal": 557,
            "amount_total": 557,
            "client_reference_id": _EMAIL,
            "created": created,
            "currency": "usd",
            "customer": customer,
            "customer_details": {"email": _EMAIL, "name": "Owner"},
            "metadata": metadata,
            "mode": "payment",
            "payment_intent": "pi_1",
            "payment_status": "paid",
            "status": "complete",
            "ui_mode": "hosted" if customer else "embedded",
        },
    )


def _refund(engine: Engine, cents: int, event_id: str = "evt_refund") -> None:
    """Deliver a refund of the test payment.

    Args:
        engine: Engine of the test schema.
        cents: Cumulative refunded cents of the charge.
        event_id: Stripe event id.
    """
    _deliver(
        engine,
        event_id,
        "charge.refunded",
        {
            "id": "ch_1",
            "object": "charge",
            "amount": 557,
            "amount_captured": 557,
            "amount_refunded": cents,
            "currency": "usd",
            "customer": None,
            "metadata": {"username": _EMAIL, "pack_id": "starter", "cents": "500"},
            "payment_intent": "pi_1",
            "refunded": cents == 557,
            "status": "succeeded",
        },
    )


def _dispute(engine: Engine) -> None:
    """Deliver a chargeback of the whole test payment.

    Args:
        engine: Engine of the test schema.
    """
    _deliver(
        engine,
        "evt_dispute",
        "charge.dispute.created",
        {
            "id": "dp_1",
            "object": "dispute",
            "amount": 557,
            "charge": "ch_1",
            "currency": "usd",
            "metadata": {},
            "payment_intent": "pi_1",
            "reason": "fraudulent",
            "status": "needs_response",
        },
    )


def _sign_up(engine: Engine, customer: str | None, *, balance: int = 0, created: int = _PAID_AT - 3600) -> None:
    """Create the account, and its wallet when it has one.

    Args:
        engine: Engine of the test schema.
        customer: Stripe customer id of the wallet; ``None`` for an account without a wallet.
        balance: Purchased cents of the wallet.
        created: Unix time of the sign-up.
    """
    with Session(engine) as session:
        session.add(
            UserModel(email=_EMAIL, name="Owner", password_hash="x", created_at=datetime.fromtimestamp(created, UTC))
        )
        if customer is not None:
            session.add(
                BillingCustomerModel(
                    username=_EMAIL, stripe_customer_id=customer, balance_cents=balance, grant_remaining=0
                )
            )
        session.commit()


def _delete(engine: Engine) -> None:
    """Delete the account and commit.

    Args:
        engine: Engine of the test schema.
    """
    with Session(engine) as session:
        delete_account(session, _EMAIL, registry_for=lambda: None)
        session.commit()


def _wallets(engine: Engine) -> dict[str, tuple[int, int, int]]:
    """Read every wallet.

    Args:
        engine: Engine of the test schema.

    Returns:
        Balance, grant and debt per wallet name; a closed wallet is named ``closed``.
    """
    with Session(engine) as session:
        rows = session.scalars(select(BillingCustomerModel)).all()
        names = ["closed" if row.username.startswith("deleted-user-") else row.username for row in rows]
        assert len(set(names)) == len(names)
        return {
            name: (row.balance_cents, row.grant_remaining or 0, row.debt_cents)
            for name, row in zip(names, rows, strict=True)
        }


def _ledger(engine: Engine) -> list[tuple[str, str, int, int | None]]:
    """Read every ledger row of a wallet in the order written.

    An event that waits for its top-up belongs to no wallet and must move no money.

    Args:
        engine: Engine of the test schema.

    Returns:
        Owner (``closed`` for a closed wallet), kind, delta and uncollected cents of each row.
    """
    with Session(engine) as session:
        rows = session.scalars(select(WalletLedgerModel).order_by(WalletLedgerModel.id)).all()
        assert not any(row.delta_cents for row in rows if row.username == "payment-without-topup")
        return [
            (
                "closed" if row.username.startswith("deleted-user-") else row.username,
                row.kind,
                row.delta_cents,
                row.uncollected_cents,
            )
            for row in rows
            if row.username != "payment-without-topup"
        ]


_CLOSED_TOPUP = [("closed", "topup", 500, None), ("closed", "closure", -500, None)]


@pytest.mark.parametrize(
    ("wallet", "customer"),
    [
        pytest.param("cus_1", "cus_1", id="hosted-checkout"),
        pytest.param("cus_1", None, id="embedded-checkout"),
        pytest.param(local_customer_id(_EMAIL), None, id="embedded-local-wallet"),
        pytest.param(None, None, id="embedded-without-wallet"),
    ],
)
@pytest.mark.parametrize("signed_up_again", [False, True])
def test_payment_after_deletion_stays_on_the_closed_wallet(
    database: Engine,
    alert: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    wallet: str | None,
    customer: str | None,
    signed_up_again: bool,
) -> None:
    """The webhook succeeds, nobody gets credit, and the operator learns about the payment once.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
        monkeypatch: Pytest patcher.
        wallet: Customer id of the wallet at the deletion, if the account had a wallet.
        customer: Customer id on the Checkout Session.
        signed_up_again: Whether the same email has a new account when the payment completes.
    """
    telemetry = MagicMock()
    monkeypatch.setattr(billing_service, "record_server_event", telemetry)
    _sign_up(database, wallet)
    _delete(database)
    if signed_up_again:
        _sign_up(database, "cus_2", balance=70, created=_NOW - 60)

    _pay(database, customer)
    _pay(database, customer)
    _pay(database, customer, "evt_async", "checkout.session.async_payment_succeeded")

    live = {_EMAIL: (70, 0, 0)} if signed_up_again else {}
    assert _wallets(database) == {"closed": (0, 0, 0), **live}
    assert _ledger(database) == _CLOSED_TOPUP
    alert.assert_called_once()
    assert "pi_1" in alert.call_args.kwargs["body"]
    assert _EMAIL not in str(alert.call_args)
    telemetry.assert_not_called()

    _refund(database, 557)

    assert _wallets(database) == {"closed": (0, 0, 0), **live}
    assert _ledger(database) == [*_CLOSED_TOPUP, ("closed", "closure", 500, None), ("closed", "refund", -500, None)]
    alert.assert_called_once()


@pytest.mark.parametrize("customer", ["cus_2", None])
def test_new_account_of_a_deleted_email_still_gets_its_own_payment(
    database: Engine, alert: MagicMock, customer: str | None
) -> None:
    """A checkout that the new account opened credits the new account.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
        customer: Customer id on the Checkout Session.
    """
    _sign_up(database, "cus_1")
    _delete(database)
    _sign_up(database, "cus_2", created=_PAID_AT - 60)

    _pay(database, customer)

    assert _wallets(database) == {"closed": (0, 0, 0), _EMAIL: (500, 0, 0)}
    alert.assert_not_called()


def _blocked(engine: Engine) -> bool:
    """Tell whether a transaction of the test waits for a lock.

    Args:
        engine: Engine of the test schema.

    Returns:
        Whether PostgreSQL reports a lock wait.
    """
    with engine.connect() as probe:
        return bool(
            probe.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                    "AND application_name = current_setting('application_name')"
                )
            )
        )


def _wait_until_blocked(engine: Engine, future: Future[None]) -> None:
    """Wait until a lock blocks the call of another thread.

    Args:
        engine: Engine of the test schema.
        future: The production call that must wait.
    """
    waiting = False
    deadline = time.monotonic() + 10
    while not waiting and time.monotonic() < deadline and not future.done():
        waiting = _blocked(engine)
        time.sleep(0.02)
    assert waiting


def _overlap(engine: Engine, holder: Session, call: Callable[[], None]) -> None:
    """Start a call, wait until a lock of the holder blocks it, commit the holder, then finish the call.

    Args:
        engine: Engine of the test schema.
        holder: Open transaction that owns the lock.
        call: Production call that must wait.
    """
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(call)
        try:
            _wait_until_blocked(engine, future)
        finally:
            holder.commit()
        future.result(timeout=10)


@pytest.mark.parametrize("wallet", ["cus_1", None])
def test_payment_that_overlaps_the_deletion_waits_and_stays_closed(
    database: Engine, alert: MagicMock, wallet: str | None
) -> None:
    """A webhook that starts before the deletion commits still finds the account deleted.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
        wallet: Customer id of the wallet, if the account has one.
    """
    _sign_up(database, wallet)
    with Session(database) as holder:
        delete_account(holder, _EMAIL, registry_for=lambda: None)
        _overlap(database, holder, lambda: _pay(database, wallet))

    assert _wallets(database) == {"closed": (0, 0, 0)}
    assert _ledger(database) == _CLOSED_TOPUP
    alert.assert_called_once()


def test_refund_before_a_payment_of_a_deleted_account_needs_no_manual_refund(
    database: Engine, alert: MagicMock
) -> None:
    """When the money already went back, the closed wallet nets to zero and no operator work is left.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
    """
    _sign_up(database, "cus_1")
    _delete(database)
    _refund(database, 557)
    _pay(database, "cus_1")

    assert _wallets(database) == {"closed": (0, 0, 0)}
    assert sum(row[2] for row in _ledger(database)) == 0
    alert.assert_not_called()


@pytest.mark.parametrize(
    ("early", "balance", "clawbacks"),
    [
        pytest.param([lambda e: _refund(e, 557)], 0, [("refund", -500)], id="full-refund"),
        pytest.param(
            [lambda e: _refund(e, 200, "evt_r1"), lambda e: _refund(e, 300, "evt_r2")],
            200,
            [("refund", -200), ("refund", -100)],
            id="two-partial-refunds",
        ),
        pytest.param([_dispute], 0, [("dispute", -500)], id="dispute"),
        pytest.param(
            [lambda e: _refund(e, 200), _dispute], 0, [("refund", -200), ("dispute", -300)], id="refund-and-dispute"
        ),
    ],
)
def test_money_that_went_back_before_its_topup_is_not_spendable(
    database: Engine,
    alert: MagicMock,
    early: list[Callable[[Engine], None]],
    balance: int,
    clawbacks: list[tuple[str, int]],
) -> None:
    """A refund or dispute that arrives first is applied when the top-up arrives, once.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
        early: Events that arrive before the top-up.
        balance: Purchased cents left after the top-up.
        clawbacks: Kind and delta of the clawback rows.
    """
    _sign_up(database, "cus_1")
    for deliver in [*early, *early]:
        deliver(database)

    _pay(database, "cus_1")
    _pay(database, "cus_1", "evt_async", "checkout.session.async_payment_succeeded")

    assert _wallets(database) == {_EMAIL: (balance, 0, 0)}
    assert _ledger(database) == [
        (_EMAIL, "topup", 500, None),
        *[(_EMAIL, kind, delta, None) for kind, delta in clawbacks],
    ]
    _refund(database, 557, "evt_last")
    assert _wallets(database) == {_EMAIL: (0, 0, 0)}
    assert sum(row[2] for row in _ledger(database)) == 0


def test_payment_after_the_user_lock_of_the_deletion_does_not_deadlock(database: Engine, alert: MagicMock) -> None:
    """The deletion of an account without runs locks the wallet before the user row, as the webhook does.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
    """
    _sign_up(database, "cus_1")
    payments: list[Future[None]] = []

    with ThreadPoolExecutor(max_workers=1) as executor:

        @event.listens_for(database, "after_cursor_execute")
        def _pay_after_user_lock(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
            """Start the payment when the deletion holds the user row, and wait until it is blocked.

            Args:
                _conn: The connection.
                _cursor: The cursor.
                statement: The SQL text that ran.
                *_: The other arguments of the event.
            """
            if not payments and "FROM users" in statement and statement.endswith("FOR UPDATE"):
                payments.append(executor.submit(_pay, database, None))
                _wait_until_blocked(database, payments[0])

        _delete(database)
        payments[0].result(timeout=10)

    assert _wallets(database) == {"closed": (0, 0, 0)}
    assert _ledger(database) == _CLOSED_TOPUP
    alert.assert_called_once()


def test_wallet_made_during_the_deletion_does_not_deadlock_with_a_payment(database: Engine, alert: MagicMock) -> None:
    """An account without a wallet gets one after the deletion's wallet lock, and a payment tries to lock it.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
    """
    _sign_up(database, None)
    app = FastAPI()
    app.include_router(create_account_data_router(job_store=SimpleNamespace(engine=database)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_EMAIL, role="user", groups=()
    )
    wallet_locks: list[str] = []
    payments: list[Future[None]] = []

    with ThreadPoolExecutor(max_workers=1) as executor:

        @event.listens_for(database, "after_cursor_execute")
        def _overlap_the_deletion(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
            """Commit a wallet after the deletion's wallet lock, and start the payment after its user lock.

            Args:
                _conn: The connection.
                _cursor: The cursor.
                statement: The SQL text that ran.
                *_: The other arguments of the event.
            """
            if not statement.endswith("FOR UPDATE"):
                return
            if not wallet_locks and "FROM billing_customers" in statement:
                wallet_locks.append(statement)
                with database.begin() as other:
                    other.execute(
                        insert(BillingCustomerModel)
                        .values(username=_EMAIL, stripe_customer_id="cus_late", balance_cents=0)
                        .on_conflict_do_nothing()
                    )
            elif not payments and "FROM users" in statement:
                payments.append(executor.submit(_pay, database, None))
                _wait_until_blocked(database, payments[0])

        response = TestClient(app).post("/account/delete")
        payments[0].result(timeout=10)

    assert response.status_code == 200
    assert wallet_locks
    assert _wallets(database) == {"closed": (0, 0, 0)}
    assert _ledger(database) == _CLOSED_TOPUP
    alert.assert_called_once()


def test_second_deletion_does_not_deadlock_with_a_payment(
    database: Engine, alert: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deletion that waited for another one holds no closed wallet when a late charge makes a new wallet.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
        monkeypatch: Pytest patcher.
    """
    monkeypatch.setattr(billing_service, "run_cost_cents", lambda *args, **kwargs: 7)
    _sign_up(database, "cus_1")
    payments: list[Future[None]] = []

    with ThreadPoolExecutor(max_workers=2) as executor:
        with Session(database) as first:
            delete_account(first, _EMAIL, registry_for=lambda: None)

            @event.listens_for(database, "before_cursor_execute")
            def _pay_before_the_close(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
                """Charge a late run and pay just before the second deletion locks the wallet to close it.

                Args:
                    _conn: The connection.
                    _cursor: The cursor.
                    statement: The SQL text that runs next.
                    *_: The other arguments of the event.
                """
                if payments or not statement.startswith("SELECT billing_customers.balance_cents"):
                    return
                payments.append(Future())
                StripeBillingService(engine=database).debit_run(_EMAIL, [], model=None, description="Late run")
                payments[0] = executor.submit(_pay, database, None)
                deadline = time.monotonic() + 10
                while not payments[0].done() and not _blocked(database) and time.monotonic() < deadline:
                    time.sleep(0.02)

            second = executor.submit(_delete, database)
            _wait_until_blocked(database, second)
            first.commit()
        second.result(timeout=20)
        payments[0].result(timeout=20)

    with Session(database) as session:
        wallets = session.scalars(select(BillingCustomerModel)).all()
        assert all(row.username.startswith("deleted-user-") and row.balance_cents == 0 for row in wallets)
    assert [row for row in _ledger(database) if row[1] in ("topup", "closure")] == _CLOSED_TOPUP
    # The late charge has its own alert.
    assert ["pi_1" in call.kwargs["body"] for call in alert.call_args_list] == [False, True]


@pytest.mark.parametrize("wallet", [None, local_customer_id(_EMAIL)])
@pytest.mark.parametrize("open_page", ["checkout", "portal"])
def test_deletion_during_the_stripe_customer_call_refuses_the_page(
    database: Engine, monkeypatch: pytest.MonkeyPatch, wallet: str | None, open_page: str
) -> None:
    """A deleted account gets no wallet and no Stripe page, and a new account of its email gets both.

    Args:
        database: Engine of the test schema.
        monkeypatch: Pytest patcher.
        wallet: Customer id of the wallet before the call, if the account has one.
        open_page: The Stripe page that the user opens.
    """
    _sign_up(database, wallet)
    stripe_stub = MagicMock()

    def _create_customer(**_: Any) -> SimpleNamespace:
        """Delete the account while Stripe makes the customer.

        Args:
            **_: The customer's fields.

        Returns:
            The new Stripe customer.
        """
        _delete(database)
        return SimpleNamespace(id="cus_new")

    stripe_stub.Customer.create.side_effect = _create_customer
    stripe_stub.checkout.Session.create.return_value = SimpleNamespace(url="https://stripe.test/pay")
    stripe_stub.billing_portal.Session.create.return_value = SimpleNamespace(url="https://stripe.test/pay")
    monkeypatch.setattr(StripeBillingService, "_stripe", lambda self: stripe_stub)
    service = StripeBillingService(engine=database)

    def _open() -> str:
        """Open the Stripe page.

        Returns:
            Its URL.
        """
        if open_page == "portal":
            return service.create_portal_session(_EMAIL, payment_method_update=False)
        return service.create_custom_checkout(_EMAIL, 500)

    with pytest.raises(DomainError) as refused:
        _open()

    assert (refused.value.code, refused.value.status_code) == ("auth.account_not_found", 401)
    stripe_stub.checkout.Session.create.assert_not_called()
    stripe_stub.billing_portal.Session.create.assert_not_called()
    assert _wallets(database) == ({"closed": (0, 0, 0)} if wallet else {})

    _sign_up(database, None)
    stripe_stub.Customer.create.side_effect = None
    stripe_stub.Customer.create.return_value = SimpleNamespace(id="cus_again")
    assert _open() == "https://stripe.test/pay"
    assert _wallets(database)[_EMAIL] == (0, 0, 0)


@pytest.mark.parametrize("refund_first", [True, False])
def test_overlapping_refund_and_topup_of_one_payment_see_each_other(
    database: Engine, alert: MagicMock, monkeypatch: pytest.MonkeyPatch, refund_first: bool
) -> None:
    """Two open webhook transactions of one payment run one after the other, so no refund is lost.

    Args:
        database: Engine of the test schema.
        alert: The operator alert.
        monkeypatch: Pytest patcher.
        refund_first: Whether the refund transaction is the one that commits first.
    """
    _sign_up(database, "cus_1")
    calls = [lambda: _refund(database, 557), lambda: _pay(database, "cus_1")]
    first, second = calls if refund_first else reversed(calls)
    apply = StripeBillingService._apply_event
    overlapped: list[bool] = []

    def _apply_then_overlap(self: StripeBillingService, session: Session, event: Any) -> Any:
        """Apply the first event, then run the second one while the first is still open.

        Args:
            self: The billing service.
            session: The first webhook's open transaction.
            event: The Stripe event.

        Returns:
            The result of the production method.
        """
        result = apply(self, session, event)
        if not overlapped:
            overlapped.append(True)
            session.flush()
            _overlap(database, session, second)
        return result

    monkeypatch.setattr(StripeBillingService, "_apply_event", _apply_then_overlap)
    first()

    assert _wallets(database) == {_EMAIL: (0, 0, 0)}
    assert sum(row[2] for row in _ledger(database)) == 0
    with Session(database) as session:
        assert len(session.scalars(select(BillingWebhookEventModel)).all()) == 2
