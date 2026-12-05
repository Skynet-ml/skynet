"""Prove how each charge policy splits a provider price between the run budget and the wallet."""

from __future__ import annotations

from decimal import Decimal

from core.billing.operation_pricing import ChargePolicy


def test_subscription_call_counts_its_list_price_against_the_budget_and_not_the_wallet() -> None:
    """The user's CLI plan pays the provider, so the budget counts list-price cents and the wallet pays nothing."""
    charge = ChargePolicy("subscription_model").convert(Decimal("0.0123"))

    assert charge.total == Decimal("1.23")
    assert charge.wallet == 0


def test_managed_call_still_charges_the_wallet_with_markup() -> None:
    """A hosted model call keeps its marked-up wallet charge (SKY-1144 changes only subscription calls)."""
    policy = ChargePolicy("managed_model")
    charge = policy.convert(Decimal("0.01"))

    assert charge.total == charge.wallet == Decimal(1) * policy.model_markup
