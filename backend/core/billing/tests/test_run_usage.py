"""Verify the per-run usage breakdown adds up to the run's charges for every optimizer shape."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers.optimizations import usage as usage_route
from core.api.routers.optimizations.usage import run_usage
from core.billing import pricing
from core.billing import run_usage as run_usage_module
from core.billing.budget_amounts import cent_units
from core.billing.openrouter_prices import TokenPrices
from core.billing.pricing import ModelUsage, known_token_prices, usage_cost_usd
from core.billing.run_usage import (
    BILLING_OWN_KEY,
    BILLING_SKYNET,
    BILLING_SUBSCRIPTION,
    ROLE_OTHER,
    ROLE_PROPOSER,
    ROLE_REFLECTION,
    ROLE_ROUNDING,
    ROLE_SANDBOX,
    ROLE_SCORER,
    ROLE_SETUP,
    ROLE_TASK,
    OperationRecord,
    aggregate,
    billed_cents,
    from_result,
    load_records,
    serialize,
    with_rounding,
)
from core.storage.models import (
    AgentStepModel,
    Base,
    ExecutionBudgetModel,
    ExecutionOperationModel,
    ExecutionUsageEvidenceModel,
    OptimizationShareGrantModel,
)
from core.storage.shard_map import ShardMap
from core.worker.actors import LEASE_COST_KIND, RUN_AGENT_ID
from core.worker.engine_loop import ROOT_AGENT_ID

_MANAGED = {"kind": "managed_model", "byok_fee_fraction": "0.05"}
_BYOK = {"kind": "byok_model", "byok_fee_fraction": "0"}
_SUBSCRIPTION = {"kind": "subscription_model"}


def _op(
    *,
    role: str | None = "task",
    cost_kind: str = "model",
    phase: str = "run",
    state: str = "settled",
    policy: dict[str, Any] = _MANAGED,
    cents: str = "1",
    evidence: dict[str, Any] | None = None,
    quoted_model: str | None = None,
) -> OperationRecord:
    """Build one operation record with sensible defaults."""
    return OperationRecord(phase, cost_kind, role, state, policy, cent_units(cents), evidence or {}, quoted_model)


def _call(model: str = "openai/gpt-4o-mini", **tags: str) -> dict[str, Any]:
    """Build model-call evidence with OpenAI-style usage."""
    evidence: dict[str, Any] = {
        "model": model,
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        "latency_ms": 400,
    }
    if tags:
        evidence["tags"] = tags
    return evidence


def test_dspy_run_splits_task_and_reflection_by_stage_and_candidate() -> None:
    """Group DSPy calls by role, stage and candidate while summing tokens and latency."""
    rows = aggregate(
        [
            _op(evidence=_call(stage="baseline")),
            _op(evidence=_call(stage="baseline")),
            _op(role="optimization", cents="3", evidence=_call("openai/gpt-5", stage="training", candidate="2")),
        ],
        proposer=False,
    )
    assert [(row.role, row.stage, row.candidate, row.calls) for row in rows] == [
        (ROLE_TASK, "baseline", None, 2),
        (ROLE_REFLECTION, "training", "2", 1),
    ]
    assert rows[0].input_tokens == 200
    assert rows[0].output_tokens == 40
    assert rows[0].latency_ms_total == 800
    assert rows[0].latency_calls == 2


def test_rows_add_up_to_every_charge_including_setup_and_sandbox() -> None:
    """Keep compute and setup as their own rows so the total equals what the run charged."""
    records = [
        _op(phase="setup", cents="2", evidence=_call()),
        _op(role="runtime", cost_kind="sandbox", cents="7.5", evidence={"provider": "vercel"}),
        _op(role="judge", cents="0.25", evidence=_call(candidate="1", case="ex-3")),
        _op(role="optimization", cents="4", evidence=_call("anthropic/claude-sonnet-4.5")),
    ]
    rows = aggregate(records, proposer=True)
    assert {row.role for row in rows} == {ROLE_SETUP, ROLE_SANDBOX, ROLE_SCORER, ROLE_PROPOSER}
    assert sum(row.charged_units for row in rows) == sum(record.wallet_units for record in records)
    sandbox = next(row for row in rows if row.role == ROLE_SANDBOX)
    assert sandbox.model is None
    assert sandbox.calls == 0


def test_caller_tag_decides_proposer_or_reflection_on_a_mixed_route() -> None:
    """Split an auto run's optimization route into proposer and reflection rows by the caller tag."""
    rows = aggregate(
        [
            _op(role="optimization", evidence=_call(caller="reflection")),
            _op(role="optimization", evidence=_call(caller="proposer")),
            _op(role="optimization", evidence=_call()),
        ],
        proposer=True,
    )
    assert sorted((row.role, row.calls) for row in rows) == [(ROLE_PROPOSER, 2), (ROLE_REFLECTION, 1)]


def test_batched_calls_count_without_a_response_time() -> None:
    """Leave economy-batch calls out of the average, since their wait is the batch window."""
    batched = {**_call(), "batched": True}
    del batched["latency_ms"]
    (row,) = aggregate([_op(evidence=_call()), _op(evidence=batched)], proposer=False)
    assert (row.calls, row.latency_calls, row.latency_ms_total) == (2, 1, 400)


def _own_key_call(cost: float | str | None, **usage: Any) -> dict[str, Any]:
    """Build own-key evidence whose provider reported ``cost`` in USD, or no cost for ``None``."""
    call = _call()
    return {**call, "usage": {**call["usage"], **({} if cost is None else {"cost": cost}), **usage}}


def test_own_key_calls_show_tokens_and_the_reported_cost_without_a_charge() -> None:
    """Show what the owner's provider reported, and keep it out of every Skynet amount (SKY-1443)."""
    cached = {"prompt_tokens_details": {"cached_tokens": 40}}
    rows = aggregate(
        [
            _op(policy=_BYOK, cents="0", evidence=_own_key_call(0.10, **cached)),
            _op(policy=_BYOK, cents="0", evidence=_own_key_call(0.05)),
            _op(role="runtime", cost_kind="sandbox", policy={"kind": "sandbox"}, cents="2", evidence={}),
        ],
        proposer=False,
    )
    model, sandbox = serialize(with_rounding(rows, 2))
    assert (model["role"], model["billing"], model["calls"]) == (ROLE_TASK, BILLING_OWN_KEY, 2)
    assert (model["input_tokens"], model["output_tokens"], model["cached_input_tokens"]) == (200, 40, 40)
    assert (model["latency_ms_total"], model["latency_calls"], model["calls_without_usage"]) == (800, 2, 0)
    assert model["own_key_cost_cents"] == pytest.approx(15)
    assert (model["charged_cents"], model["api_rate_cents"], model["cache_savings_cents"]) == (0, None, None)
    assert (sandbox["billing"], sandbox["charged_cents"], sandbox["own_key_cost_cents"]) == (BILLING_SKYNET, 2, None)


@pytest.mark.parametrize("cost", [None, "not a number"])
def test_one_own_key_call_without_a_cost_makes_the_cost_unknown(cost: str | None) -> None:
    """Never show the cost of a part of the calls as the whole cost."""
    records = [_op(policy=_BYOK, cents="0", evidence=_own_key_call(value)) for value in (0.10, cost)]
    (row,) = serialize(aggregate(records, proposer=False))
    assert (row["calls"], row["input_tokens"], row["own_key_cost_cents"]) == (2, 200, None)


def test_an_own_key_call_without_usage_is_marked() -> None:
    """Count the calls whose tokens are unknown, so the tab does not show their 0 as a fact."""
    records = [_op(policy=_BYOK, cents="0", evidence=evidence) for evidence in (_call(), {**_call(), "usage": None})]
    (row,) = serialize(aggregate(records, proposer=False))
    assert (row["calls"], row["calls_without_usage"], row["own_key_cost_cents"]) == (2, 1, None)


def test_historical_byok_fee_stays_a_skynet_charge_and_not_rounding() -> None:
    """Show the fee an older BYOK call charged in its own Skynet row, next to the call's own-key usage."""
    historical = {"kind": "byok_model", "byok_fee_fraction": "0.28"}
    rows = aggregate(
        [
            _op(policy=historical, cents="150", evidence=_call()),
            _op(role="runtime", cost_kind="sandbox", policy={"kind": "sandbox"}, cents="2", evidence={}),
        ],
        proposer=False,
    )
    rounded = with_rounding(rows, 152)
    assert [(row.role, row.model, row.billing, row.charged_units, row.calls) for row in rounded] == [
        (ROLE_TASK, "openai/gpt-4o-mini", BILLING_SKYNET, cent_units("150"), 0),
        (ROLE_TASK, "openai/gpt-4o-mini", BILLING_OWN_KEY, 0, 1),
        (ROLE_SANDBOX, None, BILLING_SKYNET, cent_units("2"), 0),
    ]


def test_subscription_calls_show_their_api_rate_without_a_charge() -> None:
    """Price subscription tokens at the model's API rate, apart from any charge or provider spend."""
    evidence = {**_call(), "provider": "subscription", "cli": "codex"}
    rows = aggregate(
        [
            _op(policy=_SUBSCRIPTION, cents="0", evidence=evidence),
            _op(policy=_SUBSCRIPTION, cents="0", evidence=evidence),
        ],
        proposer=False,
    )
    (row,) = rows
    assert (row.billing, row.calls, row.charged_units) == (BILLING_SUBSCRIPTION, 2, 0)
    expected = Decimal(str(usage_cost_usd(ModelUsage("openai/gpt-4o-mini", 100, 20)))) / Decimal("0.01")
    assert row.api_rate_cents == 2 * expected
    assert row.api_rate_cents > 0
    assert with_rounding(rows, 0) == rows


def test_subscription_call_on_a_model_without_an_api_price_gets_no_amount() -> None:
    """Show no API-rate amount, and not the fallback rate, for a model no price table knows."""
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=_call("acme/no-such-model-xyz"))], proposer=False)
    assert (row.billing, row.calls, row.api_rate_cents) == (BILLING_SUBSCRIPTION, 1, None)


def _subscription_call(model: str = "openai/gpt-4o-mini", cost: Any = None) -> dict[str, Any]:
    """Build subscription call evidence whose usage block carries the cost recorded at call time."""
    evidence = {**_call(model), "provider": "subscription", "cli": "codex"}
    evidence["usage"] = {**evidence["usage"], "cost": cost}
    return evidence


def test_subscription_call_uses_the_cost_recorded_at_call_time() -> None:
    """Prefer the cost the CLI dispatcher recorded over today's price table."""
    table = Decimal(str(usage_cost_usd(ModelUsage("openai/gpt-4o-mini", 100, 20)))) / Decimal("0.01")
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=_subscription_call(cost=0.5))], proposer=False)
    assert row.api_rate_cents == Decimal(50)
    assert row.api_rate_cents != table


def test_recorded_cost_prices_a_model_no_price_table_knows() -> None:
    """Show the recorded cost even when no price table knows the model today."""
    evidence = _subscription_call("acme/no-such-model-xyz", cost=0.02)
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=evidence)], proposer=False)
    assert row.api_rate_cents == Decimal(2)


@pytest.mark.parametrize("cost", [None, True, -1, "0.5"])
def test_missing_or_invalid_recorded_cost_falls_back_to_the_price_table(cost: Any) -> None:
    """Use the current price table when the recorded cost is missing, a bool, negative or not a number."""
    expected = Decimal(str(usage_cost_usd(ModelUsage("openai/gpt-4o-mini", 100, 20)))) / Decimal("0.01")
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=_subscription_call(cost=cost))], proposer=False)
    assert row.api_rate_cents == expected


def test_fallback_prices_a_call_with_one_price_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Price with the one lookup that decided the model is priced, even if a second lookup would miss."""
    answers = iter([TokenPrices(prompt=1e-6, completion=2e-6)])
    monkeypatch.setattr(pricing, "live_prices", lambda _model: next(answers, None))
    evidence = _subscription_call("acme/no-such-model-xyz")
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=evidence)], proposer=False)
    assert row.api_rate_cents == (Decimal(100) * Decimal("1e-6") + Decimal(20) * Decimal("2e-6")) / Decimal("0.01")


def test_usage_cost_uses_the_given_prices_without_a_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the price lookup when the caller passes the prices."""

    def fail(_model: str) -> None:
        """Fail if a lookup happens."""
        raise AssertionError("unexpected price lookup")

    monkeypatch.setattr(pricing, "live_prices", fail)
    prices = TokenPrices(prompt=1e-6, completion=2e-6)
    assert usage_cost_usd(ModelUsage("acme/no-such-model-xyz", 100, 20), prices=prices) == pytest.approx(1.4e-4)


_PRICES = TokenPrices(prompt=4e-6, completion=10e-6)


def _cli_call(**split: int) -> dict[str, Any]:
    """Build subscription call evidence as the CLI dispatcher records it, with a cache split."""
    evidence = _subscription_call(cost=0.5)
    evidence["usage"] = {**evidence["usage"], "prompt_tokens": 1000, "completion_tokens": 20, **split}
    return evidence


def _billing_cents(prices: TokenPrices, read: int = 0, write: int = 0) -> Decimal:
    """Price a 1000-in, 20-out call the way billing does, in cents."""
    usage = ModelUsage("m", 1000, 20, cache_read_tokens=read, cache_write_tokens=write)
    return Decimal(str(usage_cost_usd(usage, prices=prices))) / Decimal("0.01")


def test_subscription_call_prices_the_cache_split_like_billing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Price reads and writes at full input when the table has no cache rates, as billing does, for display only."""
    monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model: _PRICES)
    evidence = _cli_call(cache_read_tokens=600, cache_write_5m_tokens=150, cache_write_1h_tokens=0)
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=evidence)], proposer=False)
    cost = 1000 * 4e-6 + 20 * 10e-6
    assert row.api_rate_cents == pytest.approx(Decimal(str(cost)) / Decimal("0.01"))
    assert row.api_rate_cents == pytest.approx(_billing_cents(_PRICES, read=600, write=150))
    assert (row.input_tokens, row.cached_input_tokens, row.cache_write_tokens) == (1000, 600, 150)
    assert row.charged_units == 0


def test_no_cache_read_price_reports_no_savings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show no savings when the table has no cache-read rate, since billing then charges reads at full price."""
    monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model: _PRICES)
    (row,) = aggregate(
        [_op(policy=_SUBSCRIPTION, cents="0", evidence=_cli_call(cache_read_tokens=600))], proposer=False
    )
    assert row.cached_input_tokens == 600
    assert row.cache_savings_cents is None


def test_cache_savings_are_net_of_the_write_premium(monkeypatch: pytest.MonkeyPatch) -> None:
    """Subtract the extra cost of cache writes, at the billing write rate, from what the reads saved."""
    prices = TokenPrices(prompt=4e-6, completion=10e-6, cache_read=1e-6, cache_write=5e-6)
    monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model: prices)
    evidence = _cli_call(cache_read_tokens=600, cache_write_5m_tokens=150, cache_write_1h_tokens=0)
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=evidence)], proposer=False)
    net = 600 * 3e-6 - 150 * 1e-6
    assert row.cache_savings_cents == pytest.approx(Decimal(str(net)) / Decimal("0.01"))
    assert row.cache_savings_cents == pytest.approx(
        _billing_cents(prices) - _billing_cents(prices, read=600, write=150)
    )


def test_writes_only_call_has_negative_savings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show the write premium as a negative saving when the call read nothing from the cache."""
    prices = TokenPrices(prompt=4e-6, completion=10e-6, cache_read=1e-6, cache_write=5e-6)
    monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model: prices)
    evidence = _cli_call(cache_read_tokens=0, cache_write_5m_tokens=500, cache_write_1h_tokens=0)
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=evidence)], proposer=False)
    assert row.cache_savings_cents is not None
    assert row.cache_savings_cents < 0
    assert row.cache_savings_cents == pytest.approx(Decimal(str(-500 * 1e-6)) / Decimal("0.01"))


def test_writes_at_the_input_rate_save_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show zero savings for a writes-only call when the write rate equals the input rate."""
    prices = TokenPrices(prompt=4e-6, completion=10e-6, cache_read=1e-6, cache_write=4e-6)
    monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model: prices)
    evidence = _cli_call(cache_read_tokens=0, cache_write_5m_tokens=500, cache_write_1h_tokens=0)
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=evidence)], proposer=False)
    assert row.cache_savings_cents == pytest.approx(Decimal(0))


def test_one_hour_writes_use_the_one_hour_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Price 1-hour cache writes at the table's 1-hour rate, not the 5-minute rate."""
    prices = TokenPrices(prompt=4e-6, completion=10e-6, cache_read=1e-6, cache_write=5e-6)
    monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model: prices)
    monkeypatch.setattr(
        run_usage_module.litellm, "model_cost", {"gpt-4o-mini": {"cache_creation_input_token_cost_above_1hr": 8e-6}}
    )
    evidence = _cli_call(cache_read_tokens=0, cache_write_5m_tokens=0, cache_write_1h_tokens=100)
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=evidence)], proposer=False)
    assert row.cache_savings_cents == pytest.approx(Decimal(str(-100 * 4e-6)) / Decimal("0.01"))
    assert row.api_rate_cents == pytest.approx(Decimal(str(900 * 4e-6 + 20 * 10e-6 + 100 * 8e-6)) / Decimal("0.01"))


def test_one_hour_writes_without_a_one_hour_rate_use_the_write_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Price 1-hour writes at the 5-minute rate, then the input rate, when the table has no 1-hour rate."""
    monkeypatch.setattr(run_usage_module.litellm, "model_cost", {"gpt-4o-mini": {"input_cost_per_token": 4e-6}})
    evidence = _cli_call(cache_read_tokens=0, cache_write_5m_tokens=0, cache_write_1h_tokens=100)
    for prices, saving in (
        (TokenPrices(prompt=4e-6, completion=10e-6, cache_read=1e-6, cache_write=5e-6), -100 * 1e-6),
        (TokenPrices(prompt=4e-6, completion=10e-6, cache_read=1e-6), 0.0),
    ):
        monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model, p=prices: p)
        (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=evidence)], proposer=False)
        assert row.cache_savings_cents == pytest.approx(Decimal(str(saving)) / Decimal("0.01"))


def test_one_hour_rate_reads_the_real_table_for_an_openrouter_slug() -> None:
    """Find the 1-hour rate of a dotted OpenRouter slug in the real LiteLLM table."""
    meta = run_usage_module.litellm.model_cost.get("claude-haiku-4-5", {})
    expected = meta.get("cache_creation_input_token_cost_above_1hr") or 2 * 1e-6
    assert run_usage_module._write_1h_rate("anthropic/claude-haiku-4.5", 1e-6) == pytest.approx(expected)


def test_anthropic_model_without_a_one_hour_rate_uses_twice_the_input_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Price 1-hour writes of an Anthropic model missing from the table at 2x the input rate."""
    monkeypatch.setattr(run_usage_module.litellm, "model_cost", {})
    assert run_usage_module._write_1h_rate("anthropic/claude-opus-4.7", 5e-6) == pytest.approx(10e-6)
    assert run_usage_module._write_1h_rate("openai/gpt-4o-mini", 5e-6) is None


def test_cache_read_uses_the_model_cache_rate_when_known(monkeypatch: pytest.MonkeyPatch) -> None:
    """Price cache reads at the table's own cache-read rate when it has one."""
    prices = TokenPrices(prompt=4e-6, completion=10e-6, cache_read=1e-6)
    monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model: prices)
    (row,) = aggregate(
        [_op(policy=_SUBSCRIPTION, cents="0", evidence=_cli_call(cache_read_tokens=1000))], proposer=False
    )
    assert row.cache_savings_cents == pytest.approx(Decimal(str(1000 * 3e-6)) / Decimal("0.01"))


def test_old_subscription_call_without_a_split_shows_no_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the call-time cost and leave every cache field empty for a call with no split."""
    prices = TokenPrices(prompt=4e-6, completion=10e-6, cache_read=1e-6)
    monkeypatch.setattr(run_usage_module, "cached_token_prices", lambda _model: prices)
    (row,) = aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=_subscription_call(cost=0.5))], proposer=False)
    assert row.api_rate_cents == Decimal(50)
    assert (row.cached_input_tokens, row.cache_write_tokens, row.cache_savings_cents) == (None, None, None)
    document = serialize([row])[0]
    assert (document["cached_input_tokens"], document["cache_savings_cents"]) == (None, None)


def test_provider_cache_shapes_count_as_cached_input() -> None:
    """Read cached input from OpenAI details and Anthropic fields, and never charge for it."""
    openai = {
        **_call(),
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 40}},
    }
    anthropic = {
        **_call(),
        "usage": {
            "input_tokens": 10,
            "cache_read_input_tokens": 60,
            "cache_creation_input_tokens": 30,
            "output_tokens": 5,
        },
    }
    rows = aggregate([_op(evidence=openai), _op(evidence=anthropic)], proposer=False)
    (row,) = rows
    assert (row.input_tokens, row.cached_input_tokens, row.cache_write_tokens) == (200, 100, 30)
    assert row.charged_units == 2 * cent_units("1")
    assert row.api_rate_cents is None


def test_unpriced_model_has_no_cache_savings() -> None:
    """Show no savings amount for a model no price table knows."""
    (row,) = aggregate([_op(evidence=_call("acme/no-such-model-xyz"))], proposer=False)
    assert row.cache_savings_cents is None
    assert serialize([row])[0]["cache_savings_cents"] is None


def test_only_subscription_calls_get_an_api_rate() -> None:
    """Leave managed rows without an API-rate amount."""
    (row,) = aggregate([_op(evidence=_call())], proposer=False)
    assert row.api_rate_cents is None


def test_unsettled_and_undispatched_calls() -> None:
    """Count in-flight calls as pending, and never count a reservation that sent nothing as a call."""
    (row,) = aggregate(
        [
            _op(state="pending", cents="0", evidence=_call()),
            _op(state="reserved", cents="0", quoted_model="openai/gpt-4o-mini"),
        ],
        proposer=False,
    )
    assert row.calls == 1
    assert row.pending_calls == 2


def test_anthropic_usage_counts_cached_input() -> None:
    """Count Anthropic's separately reported cache tokens as input."""
    usage = {"input_tokens": 10, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 5, "output_tokens": 7}
    (row,) = aggregate([_op(evidence={"model": "anthropic/claude", "usage": usage})], proposer=False)
    assert (row.input_tokens, row.output_tokens) == (105, 7)


def test_rounding_row_brings_the_rows_up_to_the_billed_charge() -> None:
    """Add the gap to whole billed cents as its own row, so the rows equal the charge."""
    rows = aggregate(
        [_op(cents="0.4", evidence=_call()), _op(role="runtime", cost_kind="sandbox", cents="0.3")], proposer=False
    )
    rounded = with_rounding(rows, 1)
    assert rounded[-1].role == ROLE_ROUNDING
    assert sum(row.charged_units for row in rounded) == cent_units(1)
    assert with_rounding(rows, None) == rows


def test_no_rounding_row_when_rows_already_match() -> None:
    """Leave whole-cent rows alone."""
    rows = aggregate([_op(cents="2", evidence=_call())], proposer=False)
    assert with_rounding(rows, 2) == rows


def test_serialize_renders_cents() -> None:
    """Render units as cents for JSON."""
    (document,) = serialize(aggregate([_op(cents="1.23456789", evidence=_call())], proposer=False))
    assert document["charged_cents"] == 1.2346
    assert "provider_cents" not in document
    assert "unpriced_calls" not in document
    assert document["api_rate_cents"] is None
    assert document["billing"] == BILLING_SKYNET
    (subscription,) = serialize(aggregate([_op(policy=_SUBSCRIPTION, cents="0", evidence=_call())], proposer=False))
    assert subscription["charged_cents"] == 0
    assert isinstance(subscription["api_rate_cents"], float)
    assert subscription["api_rate_cents"] > 0


_LEGACY_RESULT: dict[str, Any] = {
    "usage_by_model": [
        {"model": "litellm_proxy/openai/gpt-4.1-nano", "input_tokens": 15465, "output_tokens": 923},
        {"model": "litellm_proxy/openai/gpt-4.1", "input_tokens": 4476, "output_tokens": 311},
    ],
    "lm_activity": {
        "generation": {
            "baseline": {"calls": 5, "avg_response_time_ms": 1000.0},
            "training": {"calls": 61, "avg_response_time_ms": 500.0},
        },
        "reflection": {"training": {"calls": 1, "avg_response_time_ms": 7000.0}},
    },
    "details": {"billing": {"outcome": "billed", "cents": 3}},
}


def test_budgetless_run_is_rebuilt_from_its_result_and_adds_up_to_the_stamp() -> None:
    """Split a pre-budget run by model and role, with the billed stamp spread across the rows."""
    rows = from_result(
        _LEGACY_RESULT,
        task_model="openrouter/openai/gpt-4.1-nano",
        reflection_model="openrouter/openai/gpt-4.1",
        proposer=False,
    )
    assert [(row.role, row.model, row.calls, row.input_tokens) for row in rows] == [
        (ROLE_TASK, "litellm_proxy/openai/gpt-4.1-nano", 66, 15465),
        (ROLE_REFLECTION, "litellm_proxy/openai/gpt-4.1", 1, 4476),
    ]
    assert rows[0].latency_ms_total == 5 * 1000 + 61 * 500
    assert all(row.billing == BILLING_SKYNET for row in rows)
    assert sum(row.charged_units for row in rows) == cent_units(3)


def test_budgetless_charge_without_usage_keeps_its_own_row() -> None:
    """Keep a stamped charge visible even when the result recorded no model usage."""
    (row,) = from_result(
        {"details": {"billing": {"outcome": "billed", "cents": 2}}},
        task_model=None,
        reflection_model=None,
        proposer=False,
    )
    assert row.charged_units == cent_units(2)


def test_usage_route_falls_back_to_the_result_when_the_run_has_no_budget() -> None:
    """Show an older run's recorded usage instead of an empty tab when no budget is linked."""
    job = {
        "status": "success",
        "execution_budget_id": None,
        "payload_overview": {
            "model_name": "openrouter/openai/gpt-4.1-nano",
            "reflection_model_name": "openrouter/openai/gpt-4.1",
        },
        "result": _LEGACY_RESULT,
    }
    usage = run_usage(object(), job)
    assert sum(row["calls"] for row in usage["rows"]) == 67
    assert sum(row["input_tokens"] + row["output_tokens"] for row in usage["rows"]) == 21175
    assert sum(row["charged_cents"] for row in usage["rows"]) == pytest.approx(3)
    assert usage["settling"] is False


@pytest.mark.parametrize("fee_cents", [7, 0])
def test_usage_route_keeps_the_fee_of_a_budgetless_byok_run_apart_from_its_usage(fee_cents: int) -> None:
    """Show a budgetless BYOK run's own-key tokens, and its stamped Skynet fee in a row of its own."""
    details = {"billing": {"outcome": "billed", "cents": fee_cents}} if fee_cents else {}
    job = {
        "status": "success",
        "execution_budget_id": None,
        "payload_overview": {"model_name": "openrouter/openai/gpt-4.1-nano", "token_source": "byok"},
        "result": {**_LEGACY_RESULT, "details": details},
    }
    usage = run_usage(object(), job)
    own = [row for row in usage["rows"] if row["billing"] == BILLING_OWN_KEY]
    assert sum(row["input_tokens"] + row["output_tokens"] for row in own) == 21175
    assert {(row["charged_cents"], row["own_key_cost_cents"]) for row in own} == {(0, None)}
    charged = [row for row in usage["rows"] if row["billing"] != BILLING_OWN_KEY]
    assert [(row["role"], row["model"], row["charged_cents"], row["calls"]) for row in charged] == (
        [(ROLE_OTHER, None, fee_cents, 0)] if fee_cents else []
    )
    assert usage["own_key"] is True


@pytest.mark.parametrize(
    ("overview", "own_key"),
    [
        ({"token_source": "managed", "token_sources_by_model": {"a": "managed", "b": "byok"}}, True),
        ({"token_source": "managed", "token_sources_by_model": {"a": "managed"}}, False),
        ({"token_source": "byok"}, True),
        ({}, False),
    ],
)
def test_usage_route_flags_a_run_that_used_the_owners_key(overview: dict[str, Any], own_key: bool) -> None:
    """Flag a run when any of its models used the owner's key, also when other models did not."""
    job = {"status": "success", "execution_budget_id": None, "payload_overview": overview, "result": {}}
    assert run_usage(object(), job)["own_key"] is own_key


# A local CLI-subscription run: local mode makes the reflection model, and so the run, byok.
_LOCAL_JOB: dict[str, Any] = {
    "optimization_id": "run-1",
    "status": "success",
    "execution_budget_id": "budget-1",
    "payload_overview": {
        "reflection_model_name": "openai/gpt-4o-mini",
        "token_source": "byok",
        "token_sources_by_model": {"openai/gpt-4o-mini": "byok"},
    },
    "result": {},
}


def _local_store(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, records: list[OperationRecord], *steps: tuple[str, str]
) -> SimpleNamespace:
    """Serve the run's operation records and commit one step for each ``(agent_id, kind)`` pair."""
    monkeypatch.setattr(usage_route, "load_records", lambda _engine, _budget_id: records)
    monkeypatch.setattr(usage_route, "billed_cents", lambda _engine, _budget_id: 0)
    with Session(engine) as session, session.begin():
        for seq, (agent_id, kind) in enumerate(steps):
            session.add(
                AgentStepModel(
                    step_id=f"run-1:{agent_id}:{seq}",
                    run_id="run-1",
                    agent_id=agent_id,
                    seq=seq,
                    kind=kind,
                    execution_generation=1,
                    grant_list_id="grants",
                    pack_key="pack",
                    pack_offset=0,
                    pack_length=1,
                )
            )
    return SimpleNamespace(engine=engine, step_log_shards=ShardMap(engine))


def _loop_records() -> list[OperationRecord]:
    """Return an engine loop run's lease slice and its two subscription CLI calls."""
    lease = _op(role=None, cost_kind=LEASE_COST_KIND, policy={}, cents="5")
    cli = [_op(role="optimization", policy=_SUBSCRIPTION, cents="0", evidence=_subscription_call()) for _ in "ab"]
    return [lease, *cli]


@pytest.mark.parametrize(
    ("steps", "own_key"),
    [
        ((), False),
        # The run agent's model steps are generation checkpoints, not model calls.
        (((RUN_AGENT_ID, "model"),), False),
        # A CLI proposer works in a box: a command step, not a call to the loop's model.
        (((ROOT_AGENT_ID, "command"),), False),
        (((ROOT_AGENT_ID, "model"),), True),
    ],
)
def test_engine_loop_run_flags_the_owners_key_only_after_a_model_step(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, steps: tuple[tuple[str, str], ...], own_key: bool
) -> None:
    """Read an engine loop run's own-key flag from a committed call to its BYOK model."""
    store = _local_store(monkeypatch, engine, _loop_records(), *steps)
    usage = run_usage(store, _LOCAL_JOB)
    assert usage["own_key"] is own_key
    # The loop records no usage for these calls, so they show as calls with unknown tokens and cost.
    rows = [row for row in usage["rows"] if row["billing"] == BILLING_OWN_KEY]
    assert [
        (row["model"], row["calls"], row["calls_without_usage"], row["own_key_cost_cents"], row["charged_cents"])
        for row in rows
    ] == ([("openai/gpt-4o-mini", 1, 1, None, 0)] if own_key else [])


def test_engine_loop_model_step_on_a_managed_model_is_no_own_key_call(
    monkeypatch: pytest.MonkeyPatch, engine: Engine
) -> None:
    """Leave the flag off when the loop's model runs on Skynet's key."""
    store = _local_store(monkeypatch, engine, _loop_records(), (ROOT_AGENT_ID, "model"))
    overview = {**_LOCAL_JOB["payload_overview"], "token_sources_by_model": {"openai/gpt-4o-mini": "managed"}}
    assert run_usage(store, {**_LOCAL_JOB, "payload_overview": overview})["own_key"] is False


@pytest.mark.parametrize(("byok_call", "own_key"), [(False, False), (True, True)])
def test_budgeted_run_flags_the_owners_key_after_a_gateway_byok_call(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, byok_call: bool, own_key: bool
) -> None:
    """Read a budgeted run's own-key flag from its calls, not from its BYOK reflection setting."""
    records = [_op(policy=_SUBSCRIPTION, cents="0", evidence=_subscription_call())]
    if byok_call:
        records.append(_op(policy=_BYOK, cents="0", evidence=_call()))
    store = _local_store(monkeypatch, engine, records)
    assert run_usage(store, _LOCAL_JOB)["own_key"] is own_key


def test_only_the_run_owner_gets_the_own_key_cost(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> None:
    """Leave the own-key cost out for a viewer and an admin, and keep the rest of each row the same (SKY-1443)."""
    records = [
        _op(policy=_BYOK, cents="0", evidence=_own_key_call(0.42)),
        _op(policy=_MANAGED, cents="3", evidence=_call()),
    ]
    store = _local_store(monkeypatch, engine, records)
    job = {**_LOCAL_JOB, "payload_overview": {**_LOCAL_JOB["payload_overview"], "username": "alice"}}
    store.get_job = lambda _run_id: job
    with Session(engine) as session, session.begin():
        session.add(
            OptimizationShareGrantModel(
                optimization_id="run-1", grantee_username="bob", role="viewer", created_by="alice"
            )
        )
    router = APIRouter()
    usage_route.register_usage_routes(router, job_store=store)
    app = FastAPI()
    app.include_router(router)
    usage = {}
    for name, role in (("alice", "user"), ("bob", "user"), ("root", "admin")):
        user = AuthenticatedUser(username=name, role=role, groups=())
        app.dependency_overrides[get_authenticated_user] = lambda user=user: user
        usage[name] = TestClient(app).get("/optimizations/run-1/usage").json()

    assert [row["own_key_cost_cents"] for row in usage["alice"]["rows"] if row["billing"] == BILLING_OWN_KEY] == [42]
    for row in usage["alice"]["rows"]:
        del row["own_key_cost_cents"]
    assert usage["bob"] == usage["root"] == usage["alice"]


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Create a private billing database."""
    database = create_engine(f"sqlite:///{tmp_path / 'usage.db'}")
    Base.metadata.create_all(database)
    yield database
    database.dispose()


def test_load_records_merges_evidence_per_operation(engine: Engine) -> None:
    """Read each operation with its evidence rows merged in order, and ignore other budgets."""
    now = datetime.now(UTC)
    with Session(engine) as session:
        for budget_id in ("b1", "b2"):
            session.add(
                ExecutionBudgetModel(
                    id=budget_id,
                    username="alice",
                    creation_key=budget_id,
                    creation_fingerprint="f",
                    total_cents=100,
                    created_at=now,
                    updated_at=now,
                )
            )
        for index, budget_id in enumerate(("b1", "b2")):
            session.add(
                ExecutionOperationModel(
                    id=f"op{index}",
                    budget_id=budget_id,
                    operation_key="k",
                    attempt=0,
                    generation=0,
                    phase="run",
                    cost_kind="model",
                    role="task",
                    request_fingerprint="r",
                    admission_fingerprint="a",
                    price_snapshot={"policy": _MANAGED},
                    state="settled",
                    max_units=cent_units(5),
                    max_wallet_units=cent_units(5),
                    actual_units=cent_units(2),
                    actual_wallet_units=cent_units(2),
                    created_at=now,
                    updated_at=now,
                )
            )
        for offset, evidence in enumerate((_call(stage="training"), {"generation": {"total_cost": 0.02}})):
            session.add(
                ExecutionUsageEvidenceModel(
                    id=f"ev{offset}",
                    operation_id="op0",
                    evidence_key=f"e{offset}",
                    fingerprint="f",
                    actual_units=0,
                    actual_wallet_units=0,
                    billed_cents=0,
                    final=True,
                    evidence=evidence,
                    created_at=now + timedelta(seconds=offset),
                )
            )
        session.commit()
    (record,) = load_records(engine, "b1")
    assert billed_cents(engine, "b1") == 0
    assert billed_cents(engine, "missing") is None
    assert record.policy == _MANAGED
    assert record.wallet_units == cent_units(2)
    assert record.evidence["tags"] == {"stage": "training"}
    assert "generation" in record.evidence


def test_known_token_prices_skips_the_fallback_rate() -> None:
    """Return a priced model's rates, and ``None`` where pricing would fall back to the default."""
    assert known_token_prices("openai/gpt-4o-mini") is not None
    assert known_token_prices("acme/no-such-model-xyz") is None
