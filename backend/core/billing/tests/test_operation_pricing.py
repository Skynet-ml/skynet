"""Prove how each charge policy splits a provider price between the run budget and the wallet."""

from __future__ import annotations

from decimal import Decimal

import pytest

from core.billing.operation_pricing import ChargePolicy, operation_quote
from core.billing.vercel_usage import vercel_charge_policy
from core.config import Settings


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


def test_default_markups_pass_the_provider_cost_through() -> None:
    """A model dollar also carries OpenRouter's 5.5% credit fee, and a sandbox dollar carries nothing (SKY-950)."""
    assert Settings.model_fields["usage_markup"].default == 1.055
    assert Settings.model_fields["sandbox_markup"].default == 1.0


@pytest.mark.parametrize("usd", [Decimal("0.01"), Decimal(5)])
def test_box_on_the_users_own_sandbox_key_costs_nothing(usd: Decimal) -> None:
    """The hold is $0, and the usage adapters settle the recorded policy at $0 too (SKY-950)."""
    quote = operation_quote({"vcpus": 2}, usd, ChargePolicy.own_key_sandbox(), {})

    assert quote.maximum.total == quote.maximum.wallet == 0
    settled = vercel_charge_policy(quote.price_snapshot).convert(usd)
    assert settled.total == settled.wallet == 0
