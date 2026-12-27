"""Prove on PostgreSQL that concurrent transactions cannot lose a wallet change."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session

from core.billing import service as billing_service
from core.billing.service import StripeBillingService
from core.config import app_env, settings
from core.storage.models import Base, BillingCustomerModel, BillingWebhookEventModel, WalletLedgerModel

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """Yield an engine on its own schema, with Stripe signatures and side effects stubbed.

    Args:
        monkeypatch: Pytest patcher.

    Yields:
        Engine with one account, ``alice``, that holds 50 purchased cents.
    """
    assert TEST_DB_URL
    schema = f"wallet_lock_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema}", "application_name": schema})
    monkeypatch.setattr(settings, "stripe_secret_key", SecretStr("sk_test_fixture"))
    monkeypatch.setattr(settings, "stripe_webhook_secret", SecretStr("whsec_fixture"))
    for name in ("record_server_event", "check_float", "send_alert"):
        monkeypatch.setattr(billing_service, name, lambda *args, **kwargs: None)
    try:
        models = (BillingCustomerModel, WalletLedgerModel, BillingWebhookEventModel)
        Base.metadata.create_all(engine, tables=[Base.metadata.tables[model.__tablename__] for model in models])
        with Session(engine) as session:
            session.add(
                BillingCustomerModel(
                    username="alice", stripe_customer_id="cus_alice", balance_cents=50, grant_remaining=0
                )
            )
            session.commit()
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _event(event_id: str, event_type: str, **fields: Any) -> dict[str, Any]:
    """Build a Stripe event for the ``pi_1`` purchase of alice.

    Args:
        event_id: Stripe event id.
        event_type: Stripe event type.
        **fields: Extra fields of the event object.

    Returns:
        The event dict that the webhook reads.
    """
    return {"id": event_id, "type": event_type, "data": {"object": {"payment_intent": "pi_1", **fields}}}


def _checkout(event_id: str, event_type: str = "checkout.session.completed") -> dict[str, Any]:
    """Build a paid 500-cent checkout event.

    Args:
        event_id: Stripe event id.
        event_type: Stripe event type.

    Returns:
        The checkout event.
    """
    return _event(
        event_id,
        event_type,
        mode="payment",
        payment_status="paid",
        customer="cus_alice",
        metadata={"username": "alice", "cents": "500"},
    )


def _race(database: Engine, change: dict[str, int], calls: list[Callable[[], Any]]) -> None:
    """Run calls that all overlap one open transaction that changes alice's wallet.

    Args:
        database: Engine of the test schema.
        change: Wallet columns that the open transaction adds to.
        calls: Production calls. Each one must wait for the open transaction.
    """
    with ThreadPoolExecutor(max_workers=len(calls)) as executor:
        with Session(database) as holder:
            wallet = holder.get(BillingCustomerModel, "alice", with_for_update=True)
            for column, delta in change.items():
                setattr(wallet, column, delta + (getattr(wallet, column) or 0))
            holder.flush()
            futures = [executor.submit(call) for call in calls]
            deadline = time.monotonic() + 10
            waiting = 0
            while waiting < len(calls) and time.monotonic() < deadline:
                with database.connect() as probe:
                    waiting = probe.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                            "AND application_name = current_setting('application_name')"
                        )
                    )
                time.sleep(0.02)
            holder.commit()
        for future in futures:
            future.result(timeout=10)
    assert waiting == len(calls)


def _deliver(database: Engine, event: dict[str, Any]) -> Callable[[], None]:
    """Return a call that delivers one event through the production webhook handler.

    Args:
        database: Engine of the test schema.
        event: The Stripe event.

    Returns:
        The delivery call.
    """
    return lambda: StripeBillingService(engine=database).handle_webhook(str(event["id"]).encode(), "sig")


def _wallet(database: Engine) -> tuple[int, int | None, int]:
    """Read alice's wallet.

    Args:
        database: Engine of the test schema.

    Returns:
        Purchased cents, grant cents and debt cents.
    """
    with Session(database) as session:
        row = session.get_one(BillingCustomerModel, "alice")
        return row.balance_cents, row.grant_remaining, row.debt_cents


def _deltas(database: Engine) -> list[int]:
    """Read alice's ledger deltas.

    Args:
        database: Engine of the test schema.

    Returns:
        The signed cents of each ledger row, oldest first.
    """
    with Session(database) as session:
        return list(session.scalars(select(WalletLedgerModel.delta_cents).order_by(WalletLedgerModel.id)))


def test_checkout_keeps_a_concurrent_debit(database: Engine) -> None:
    """A top-up adds to the balance that a concurrent debit left, and a redelivery adds nothing."""
    event = _checkout("evt_1")
    with patch("stripe.Webhook.construct_event", return_value=event):
        _race(database, {"balance_cents": -30}, [_deliver(database, event)])
        _deliver(database, event)()
    assert _wallet(database) == (520, 0, 0)
    assert _deltas(database) == [500]


def test_checkout_repays_a_concurrent_debt(database: Engine) -> None:
    """A top-up repays the debt that a concurrent clawback recorded."""
    event = _checkout("evt_1")
    with patch("stripe.Webhook.construct_event", return_value=event):
        _race(database, {"balance_cents": -50, "debt_cents": 200}, [_deliver(database, event)])
    assert _wallet(database) == (300, 0, 0)


def test_two_concurrent_events_of_one_purchase_credit_once(database: Engine) -> None:
    """The completion and the async success of one purchase credit it once when they overlap."""
    events = {
        b"evt_1": _checkout("evt_1"),
        b"evt_2": _checkout("evt_2", "checkout.session.async_payment_succeeded"),
    }
    with patch("stripe.Webhook.construct_event", side_effect=lambda payload, *_: events[payload]):
        _race(database, {}, [_deliver(database, event) for event in events.values()])
    assert _wallet(database) == (550, 0, 0)
    assert _deltas(database) == [500]


@pytest.mark.parametrize(
    "second",
    [
        _event("evt_2", "charge.refunded", amount_refunded=500),
        _event("evt_2", "charge.dispute.created", amount=500),
    ],
    ids=["refund", "dispute"],
)
def test_concurrent_clawbacks_never_take_more_than_the_purchase(database: Engine, second: dict[str, Any]) -> None:
    """Overlapping refund and dispute events reverse one purchase once."""
    with Session(database) as session:
        session.get_one(BillingCustomerModel, "alice").balance_cents = 550
        session.add(WalletLedgerModel(username="alice", delta_cents=500, kind="topup", stripe_payment_intent_id="pi_1"))
        session.commit()
    events = {b"evt_1": _event("evt_1", "charge.refunded", amount_refunded=300), b"evt_2": second}
    with patch("stripe.Webhook.construct_event", side_effect=lambda payload, *_: events[payload]):
        _race(database, {}, [_deliver(database, event) for event in events.values()])
    assert _wallet(database) == (50, 0, 0)
    assert sum(_deltas(database)) == 0


@pytest.mark.parametrize("read", ["get_wallet", "spendable_cents"])
def test_a_read_that_seeds_the_grant_keeps_a_concurrent_draw(
    database: Engine, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """A wallet read does not restore grant cents that a concurrent run spent."""
    monkeypatch.setattr(billing_service, "grant_cents", lambda: 100)
    monkeypatch.setattr(billing_service, "account_committed_cents", lambda *args, **kwargs: 0)
    with Session(database) as session:
        session.get_one(BillingCustomerModel, "alice").grant_remaining = None
        session.commit()
    service = StripeBillingService(engine=database)
    # The open transaction stands for a run that seeds 100 grant cents and spends 60.
    _race(database, {"grant_remaining": 40}, [lambda: getattr(service, read)("alice")])
    assert _wallet(database) == (50, 40, 0)
