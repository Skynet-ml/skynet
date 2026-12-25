"""Break one run's charges and model activity down from its billing records.

Every billed model call and sandbox charge of a run is an execution operation
on the run's budget, so summing operations adds up exactly to what the run
charged, for every optimizer alike. Rows are pre-aggregated per role, model,
stage, candidate and kind; the client regroups them by any of those.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

import litellm
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..storage.models import ExecutionBudgetModel, ExecutionOperationModel, ExecutionUsageEvidenceModel
from .budget_amounts import CENT_SCALE, cents_from_units
from .model_dispatch import usage_charge
from .openrouter_prices import TokenPrices
from .operation_pricing import UnpricedOperationError
from .pricing import CENT_USD_VALUE, ModelUsage, cached_token_prices, known_token_prices, usage_cost_usd
from .usage_tags import CALLER_PROPOSER, CALLER_REFLECTION

ROLE_TASK = "task"
ROLE_REFLECTION = "reflection"
ROLE_PROPOSER = "proposer"
ROLE_SCORER = "scorer"
ROLE_SANDBOX = "sandbox"
ROLE_SETUP = "setup"
ROLE_OTHER = "other"
ROLE_ROUNDING = "rounding"

BILLING_SKYNET = "skynet"
BILLING_SUBSCRIPTION = "subscription"
BILLING_OWN_KEY = "own_key"

_CALL_STATES = ("dispatched", "pending", "settled")
_UNSETTLED_STATES = ("reserved", "dispatched", "pending")


@dataclass
class UsageRow:
    """One aggregate of operations sharing a role, model, stage, candidate, billing and kind."""

    role: str
    model: str | None
    stage: str | None
    candidate: str | None
    billing: str
    kind: str | None = None
    charged_units: int = 0
    api_rate_cents: Decimal | None = None
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int | None = None
    cache_write_tokens: int | None = None
    cache_savings_cents: Decimal | None = None
    latency_ms_total: int = 0
    latency_calls: int = 0
    pending_calls: int = 0
    # On an own-key row only: what the owner's provider reported for these calls, never a Skynet charge.
    own_key_cost_cents: Decimal = Decimal(0)
    calls_without_cost: int = 0
    calls_without_usage: int = 0


@dataclass(frozen=True)
class OperationRecord:
    """The fields of one operation and its latest evidence that the breakdown reads."""

    phase: str
    cost_kind: str
    role: str | None
    state: str
    policy: Mapping[str, Any]
    wallet_units: int
    evidence: Mapping[str, Any]
    quoted_model: str | None = None


def _role(record: OperationRecord, *, proposer: bool) -> str:
    """Name the run role an operation served.

    Args:
        record: The operation.
        proposer: Whether the run's optimization model is a proposer agent rather than DSPy reflection;
            a ``caller`` tag on the call overrides it, since auto mode runs both on one route.

    Returns:
        One of the ``ROLE_*`` names.
    """
    if record.phase == "setup":
        return ROLE_SETUP
    if record.cost_kind == "sandbox":
        return ROLE_SANDBOX
    tags = record.evidence.get("tags")
    caller = tags.get("caller") if isinstance(tags, Mapping) else None
    if caller in (CALLER_PROPOSER, CALLER_REFLECTION):
        proposer = caller == CALLER_PROPOSER
    return {
        "task": ROLE_TASK,
        "optimization": ROLE_PROPOSER if proposer else ROLE_REFLECTION,
        "judge": ROLE_SCORER,
    }.get(record.role or "", ROLE_OTHER)


def _int(value: Any) -> int:
    """Read a nonnegative token count, treating anything else as zero."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _tokens(usage: Mapping[str, Any] | None) -> tuple[int, int]:
    """Read input and output tokens from any provider usage shape.

    Args:
        usage: OpenAI-style, Anthropic-style or Responses usage, or ``None``.

    Returns:
        ``(input, output)`` tokens; Anthropic's cache tokens count as input.
    """
    if not isinstance(usage, Mapping):
        return 0, 0
    if "prompt_tokens" in usage or "completion_tokens" in usage:
        return _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens"))
    # Anthropic reports cached input apart from ``input_tokens``; Responses folds it in.
    cached = _int(usage.get("cache_read_input_tokens")) + _int(usage.get("cache_creation_input_tokens"))
    return _int(usage.get("input_tokens")) + cached, _int(usage.get("output_tokens"))


def _cache_split(usage: Mapping[str, Any] | None, input_tokens: int) -> tuple[int, int, int]:
    """Read the cached part of a call's input from any provider usage shape.

    Args:
        usage: The call's recorded usage block, or ``None``.
        input_tokens: The call's total input, from :func:`_tokens`.

    Returns:
        ``(cache_read, cache_write_5m, cache_write_1h)`` tokens, each a part of
        ``input_tokens``; all zero when the call recorded no split (calls
        recorded before the CLI dispatcher kept it, for example).
    """
    if not isinstance(usage, Mapping):
        return 0, 0, 0
    if "cache_read_tokens" in usage:
        read = _int(usage.get("cache_read_tokens"))
        write_5m, write_1h = _int(usage.get("cache_write_5m_tokens")), _int(usage.get("cache_write_1h_tokens"))
    else:
        details = next(
            (
                d
                for d in (usage.get("prompt_tokens_details"), usage.get("input_tokens_details"))
                if isinstance(d, Mapping)
            ),
            {},
        )
        read = _int(details.get("cached_tokens")) or _int(usage.get("cache_read_input_tokens"))
        write_5m = _int(details.get("cache_write_tokens")) or _int(usage.get("cache_creation_input_tokens"))
        write_1h = 0
    read = min(read, input_tokens)
    write_5m = min(write_5m, input_tokens - read)
    return read, write_5m, min(write_1h, input_tokens - read - write_5m)


def _write_1h_rate(model: str | None, input_rate: float) -> float | None:
    """Read a model's 1-hour cache-write rate from LiteLLM's static price table.

    Retries with the bare model id, and with the dots between digits as dashes,
    since OpenRouter slugs (``anthropic/claude-haiku-4.5``) differ from
    LiteLLM keys (``claude-haiku-4-5``).

    Args:
        model: Fully-qualified or bare model id, or ``None``.
        input_rate: The model's input rate per token.

    Returns:
        The USD rate per token. Anthropic models with no table rate get 2x the
        input rate, Anthropic's 1-hour write price. Otherwise ``None`` when the
        table has no positive 1-hour rate.
    """
    if not model:
        return None
    bare = model.rsplit("/", 1)[-1]
    for key in (model, bare, re.sub(r"(?<=\d)\.(?=\d)", "-", bare)):
        meta = litellm.model_cost.get(key)
        rate = meta.get("cache_creation_input_token_cost_above_1hr") if isinstance(meta, Mapping) else None
        if isinstance(rate, int | float) and rate > 0:
            return float(rate)
    if bare.startswith("claude") or model.startswith("anthropic/"):
        return 2 * input_rate
    return None


def _cache_priced_usd(
    prices: TokenPrices,
    input_tokens: int,
    output_tokens: int,
    split: tuple[int, int, int],
    write_1h_rate: float | None = None,
) -> tuple[float, float | None]:
    """Price one call with the cache split, at the rates billing uses, for display only.

    Cache reads cost the model's cache-read rate and 5-minute writes its
    cache-write rate, each the full input rate when the table has none, as in
    :func:`pricing.usage_cost_usd`. 1-hour writes cost ``write_1h_rate``, or
    the 5-minute rate when it is ``None``. Billing never uses this function.

    Args:
        prices: The model's per-token prices.
        input_tokens: All input tokens, cached ones included.
        output_tokens: Output tokens.
        split: ``(cache_read, cache_write_5m, cache_write_1h)`` from :func:`_cache_split`.
        write_1h_rate: The model's 1-hour cache-write rate, from :func:`_write_1h_rate`.

    Returns:
        ``(cost, savings)`` in USD. ``savings`` is the cost without the cache
        minus ``cost``, so the write premium counts against it and it can be
        negative. It is ``None`` when the table has no cache-read rate, since
        billing then charges cache reads at the full input rate.
    """
    read, write_5m, write_1h = split
    read_rate = prices.cache_read if prices.cache_read is not None else prices.prompt
    write_rate = prices.cache_write if prices.cache_write is not None else prices.prompt
    long_write_rate = write_1h_rate if write_1h_rate is not None else write_rate
    uncached = input_tokens - read - write_5m - write_1h
    cost = (
        uncached * prices.prompt
        + output_tokens * prices.completion
        + read * read_rate
        + write_5m * write_rate
        + write_1h * long_write_rate
    )
    if prices.cache_read is None:
        return cost, None
    return cost, input_tokens * prices.prompt + output_tokens * prices.completion - cost


def _cents(usd: float) -> Decimal:
    """Convert a display amount in USD to cents.

    Args:
        usd: The amount.

    Returns:
        The amount in cents.
    """
    return Decimal(str(usd)) / Decimal(str(CENT_USD_VALUE))


def aggregate(records: Iterable[OperationRecord], *, proposer: bool) -> list[UsageRow]:
    """Group a run's operations into usage rows.

    Args:
        records: The run budget's operations.
        proposer: Whether the run's optimization model is a proposer agent.

    Returns:
        Rows in first-seen order.
    """
    rows: dict[tuple[Any, ...], UsageRow] = {}

    def row_for(role: str, model: str | None, tags: Mapping[str, Any], billing: str) -> UsageRow:
        """Return the row for one grouping key, creating it on first use."""
        key = (role, model, tags.get("stage"), tags.get("candidate"), billing, tags.get("kind"))
        if key not in rows:
            rows[key] = UsageRow(role, model, *key[2:4], billing, kind=key[5])
        return rows[key]

    for record in records:
        raw_tags = record.evidence.get("tags")
        tags: Mapping[str, Any] = raw_tags if isinstance(raw_tags, Mapping) else {}
        model_call = record.cost_kind == "model"
        subscription = record.policy.get("kind") == "subscription_model"
        model = (str(record.evidence.get("model") or record.quoted_model or "") or None) if model_call else None
        own_key = record.policy.get("kind") == "byok_model"
        # The owner's key pays for a BYOK call, so its row holds no Skynet charge (SKY-1443). BYOK
        # calls from 2026-09-04 to 2026-11-03 still charged a Skynet fee to the wallet; it stays a
        # Skynet charge in its own row, so it does not turn into a rounding row.
        if own_key and record.wallet_units:
            row = row_for(_role(record, proposer=proposer), model, tags, BILLING_SKYNET)
            row.charged_units += record.wallet_units
        billing = BILLING_OWN_KEY if own_key else BILLING_SUBSCRIPTION if subscription else BILLING_SKYNET
        if own_key and record.state not in _CALL_STATES:
            continue
        row = row_for(_role(record, proposer=proposer), model, tags, billing)
        if not own_key:
            row.charged_units += record.wallet_units
        if record.state in _UNSETTLED_STATES:
            row.pending_calls += 1
        # A local call's list price above its reservation settles as a second operation (SKY-1144);
        # its cost joins the call's row, but it is no call of its own.
        if not model_call or record.state not in _CALL_STATES or record.evidence.get("overage") is True:
            continue
        row.calls += 1
        input_tokens, output_tokens = _tokens(record.evidence.get("usage"))
        row.input_tokens += input_tokens
        row.output_tokens += output_tokens
        split = _cache_split(record.evidence.get("usage"), input_tokens)
        # Calls recorded before the split leave the cache fields None, so old runs keep the old columns.
        if any(split):
            row.cached_input_tokens = (row.cached_input_tokens or 0) + split[0]
            row.cache_write_tokens = (row.cache_write_tokens or 0) + split[1] + split[2]
        latency = record.evidence.get("latency_ms")
        if isinstance(latency, int) and latency >= 0:
            row.latency_ms_total += latency
            row.latency_calls += 1
        if own_key:
            cost = _own_key_cents(record.evidence.get("usage"))
            row.own_key_cost_cents += cost or 0
            row.calls_without_cost += cost is None
            row.calls_without_usage += input_tokens + output_tokens == 0
            continue
        # Display only: the API-rate cost and the cache savings never enter charged_units,
        # so credit totals, spend caps and the ledger stay unaffected.
        prices = cached_token_prices(model) if model is not None else None
        usd: float | None = None
        if prices is not None:
            usd, savings = _cache_priced_usd(
                prices,
                input_tokens,
                output_tokens,
                split,
                _write_1h_rate(model, prices.prompt) if split[2] else None,
            )
            if any(split) and savings is not None:
                row.cache_savings_cents = (row.cache_savings_cents or Decimal(0)) + _cents(savings)
        if subscription and model is not None:
            # A call with no recorded split keeps its call-time list price.
            if usd is None or not any(split):
                usd = _subscription_api_rate_usd(record.evidence.get("usage"), model, input_tokens, output_tokens)
            if usd is not None:
                row.api_rate_cents = (row.api_rate_cents or Decimal(0)) + _cents(usd)
    return list(rows.values())


def _own_key_cents(usage: Any) -> Decimal | None:
    """Read what the owner's provider reported for one own-key call, in cents.

    Args:
        usage: The call's recorded usage block.

    Returns:
        The reported cost, or ``None`` when the provider gave no complete cost.
    """
    if not isinstance(usage, Mapping):
        return None
    try:
        usd = usage_charge(usage)
    except UnpricedOperationError:
        return None
    return None if usd is None else usd / Decimal(str(CENT_USD_VALUE))


def own_key_loop_row(model: str | None, calls: int, *, proposer: bool) -> UsageRow:
    """Build the row of an engine loop's own-key calls, whose tokens and cost no record holds.

    Args:
        model: The loop's model.
        calls: How many calls the loop committed.
        proposer: Whether the run's optimization model is a proposer agent.

    Returns:
        The row, with every call marked as a call without usage and cost.
    """
    role = ROLE_PROPOSER if proposer else ROLE_REFLECTION
    return UsageRow(
        role, model, None, None, BILLING_OWN_KEY, calls=calls, calls_without_cost=calls, calls_without_usage=calls
    )


def _subscription_api_rate_usd(usage: Any, model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Return what one subscription call would cost at API rates, in USD.

    Args:
        usage: The call's recorded usage block.
        model: The model the call ran on.
        input_tokens: Its input tokens.
        output_tokens: Its output tokens.

    Returns:
        The list-price cost the CLI dispatcher recorded at call time, else the
        current price table's cost, else ``None`` when no table prices the model.
    """
    cost = usage.get("cost") if isinstance(usage, Mapping) else None
    if isinstance(cost, int | float) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0:
        return float(cost)
    # One lookup only: a second one could miss after a price refresh and fall back to the
    # high billing rate.
    prices = known_token_prices(model)
    if prices is None:
        return None
    return usage_cost_usd(ModelUsage(model, input_tokens, output_tokens), prices=prices)


def _model_key(model: str | None) -> str:
    """Reduce a model id to its bare name, so a route prefix doesn't break matching.

    The submitted model and the one the LM history recorded often differ only
    in their route (``openrouter/openai/gpt-4.1`` vs ``litellm_proxy/openai/gpt-4.1``).

    Args:
        model: A model id, or ``None``.

    Returns:
        The lowercased last path segment, or ``""``.
    """
    return (model or "").rsplit("/", 1)[-1].lower()


def _leg_rows(
    leg: Mapping[str, Any],
    *,
    task_model: str | None,
    reflection_model: str | None,
    reflection_role: str,
    billing: str,
) -> list[UsageRow]:
    """Build the usage rows of one run from its recorded result.

    Args:
        leg: A single-run result.
        task_model: Model the task program ran on.
        reflection_model: Model the optimizer reflected or proposed with.
        reflection_role: ``ROLE_REFLECTION`` or ``ROLE_PROPOSER``.
        billing: Billing label every row carries.

    Returns:
        One row per role and model, with tokens, calls and latency but no charge yet.
    """
    rows: dict[tuple[str, str | None], UsageRow] = {}

    def row_for(role: str, model: str | None) -> UsageRow:
        """Return the row for one role and model, creating it on first use."""
        if (role, model) not in rows:
            rows[(role, model)] = UsageRow(role, model, None, None, billing)
        return rows[(role, model)]

    reflection_key = _model_key(reflection_model)
    usages = leg.get("usage_by_model")
    for usage in usages if isinstance(usages, list) else ():
        if not isinstance(usage, Mapping) or not isinstance(usage.get("model"), str):
            continue
        key = _model_key(usage["model"])
        reflection = bool(reflection_key) and key == reflection_key and key != _model_key(task_model)
        row = row_for(reflection_role if reflection else ROLE_TASK, usage["model"])
        row.input_tokens += _int(usage.get("input_tokens"))
        row.output_tokens += _int(usage.get("output_tokens"))
    activity = leg.get("lm_activity") if isinstance(leg.get("lm_activity"), Mapping) else {}
    for side, role, model in (
        ("generation", ROLE_TASK, task_model),
        ("reflection", reflection_role, reflection_model),
    ):
        stages = activity.get(side)
        if not isinstance(stages, Mapping):
            continue
        row = next((row for (row_role, _), row in rows.items() if row_role == role), None)
        for stats in stages.values():
            calls = _int(stats.get("calls")) if isinstance(stats, Mapping) else 0
            if not calls:
                continue
            row = row or row_for(role, model)
            row.calls += calls
            latency = stats.get("avg_response_time_ms")
            if isinstance(latency, int | float) and not isinstance(latency, bool) and latency >= 0:
                row.latency_ms_total += round(latency * calls)
                row.latency_calls += calls
    return list(rows.values())


def _usd(row: UsageRow) -> float:
    """Price a row's tokens at provider cost, or ``0.0`` when it names no model."""
    if row.model is None:
        return 0.0
    return usage_cost_usd(ModelUsage(row.model, row.input_tokens, row.output_tokens))


def _spread(rows: list[UsageRow], units: int) -> None:
    """Split a charge across rows by provider cost, falling back to tokens, then evenly.

    Args:
        rows: Rows to charge; mutated in place.
        units: The charge in cent units; the rows sum to it exactly.
    """
    if not rows or units <= 0:
        return
    weights = [_usd(row) for row in rows]
    if sum(weights) <= 0:
        weights = [float(row.input_tokens + row.output_tokens) for row in rows]
    if sum(weights) <= 0:
        weights = [1.0] * len(rows)
    total = sum(weights)
    for row, weight in zip(rows, weights, strict=True):
        row.charged_units = int(units * weight / total)
    heaviest = max(range(len(rows)), key=weights.__getitem__)
    rows[heaviest].charged_units += units - sum(row.charged_units for row in rows)


def from_result(
    result: Mapping[str, Any],
    *,
    task_model: str | None,
    reflection_model: str | None,
    proposer: bool,
    own_key: bool = False,
) -> list[UsageRow]:
    """Rebuild a run's usage rows from its own result, for runs charged without an execution budget.

    Older runs were debited once at the end from the result's ``usage_by_model``
    and left no billing operations, so this is the only record of what they
    used. The charge is the worker's ``details.billing`` stamp, split across the
    model rows so they add up to exactly what the run header shows.

    Args:
        result: The run's result.
        task_model: The run's task model.
        reflection_model: The run's reflection or proposer model, likewise.
        proposer: Whether the optimizer model is a proposer agent rather than DSPy reflection.
        own_key: Whether every model ran on the owner's key. The result holds no provider cost, and a
            stamped charge is the Skynet fee of such a run, so it gets its own row.

    Returns:
        Rows in result order; empty when the result recorded no usage.
    """
    reflection_role = ROLE_PROPOSER if proposer else ROLE_REFLECTION
    billing = BILLING_OWN_KEY if own_key else BILLING_SKYNET
    rows = _leg_rows(
        result,
        task_model=task_model,
        reflection_model=reflection_model,
        reflection_role=reflection_role,
        billing=billing,
    )
    details = result.get("details") if isinstance(result.get("details"), Mapping) else {}
    stamp = details.get("billing") if isinstance(details.get("billing"), Mapping) else {}
    units = _int(stamp.get("cents")) * CENT_SCALE if stamp.get("outcome") == "billed" else 0
    if own_key:
        for row in rows:
            row.calls_without_cost = max(row.calls, 1)
            row.calls_without_usage = 0 if row.input_tokens + row.output_tokens else max(row.calls, 1)
    charged = [] if own_key else rows
    if units and not charged:
        charged = [UsageRow(ROLE_OTHER, None, None, None, BILLING_SKYNET)]
        rows = [*rows, *charged]
    _spread(charged, units)
    return rows


def load_records(engine: Engine, budget_id: str) -> list[OperationRecord]:
    """Read a budget's operations with each one's latest evidence.

    Args:
        engine: Database engine holding the billing tables.
        budget_id: The run's execution budget.

    Returns:
        One record per operation attempt, oldest first.
    """
    with Session(engine) as session:
        operations = session.execute(
            select(ExecutionOperationModel)
            .where(ExecutionOperationModel.budget_id == budget_id)
            .order_by(ExecutionOperationModel.created_at)
        ).scalars()
        operations = list(operations)
        evidence: dict[str, Mapping[str, Any]] = {}
        if operations:
            for operation_id, document in session.execute(
                select(ExecutionUsageEvidenceModel.operation_id, ExecutionUsageEvidenceModel.evidence)
                .where(ExecutionUsageEvidenceModel.operation_id.in_([operation.id for operation in operations]))
                .order_by(ExecutionUsageEvidenceModel.created_at)
            ):
                if isinstance(document, Mapping):
                    evidence[operation_id] = {**evidence.get(operation_id, {}), **document}
        return [
            OperationRecord(
                phase=operation.phase,
                cost_kind=operation.cost_kind,
                role=operation.role,
                state=operation.state,
                policy=(operation.price_snapshot or {}).get("policy") or {},
                wallet_units=operation.actual_wallet_units,
                evidence=evidence.get(operation.id, {}),
                quoted_model=(operation.price_snapshot or {}).get("model"),
            )
            for operation in operations
        ]


def billed_cents(engine: Engine, budget_id: str) -> int | None:
    """Read how many whole cents a budget has billed to the wallet.

    Args:
        engine: Database engine holding the billing tables.
        budget_id: The run's execution budget.

    Returns:
        The billed cents, or ``None`` when the budget does not exist.
    """
    with Session(engine) as session:
        return session.execute(
            select(ExecutionBudgetModel.billed_cents).where(ExecutionBudgetModel.id == budget_id)
        ).scalar_one_or_none()


def with_rounding(rows: list[UsageRow], billed: int | None) -> list[UsageRow]:
    """Add a row for the wallet rounding its fractional charges up to whole cents.

    The wallet bills the ceiling of the run's running total, so the operations
    sum to slightly less than the charge. The extra row keeps every grouping
    adding up to exactly what the wallet charged.

    Args:
        rows: The run's usage rows.
        billed: Whole cents the budget billed, or ``None`` when unknown.

    Returns:
        ``rows``, plus a rounding row when the charge exceeds their sum.
    """
    if billed is None:
        return rows
    gap = billed * CENT_SCALE - sum(row.charged_units for row in rows)
    if gap <= 0:
        return rows
    return [
        *rows,
        UsageRow(
            role=ROLE_ROUNDING,
            model=None,
            stage=None,
            candidate=None,
            billing=BILLING_SKYNET,
            charged_units=gap,
        ),
    ]


def serialize(rows: Iterable[UsageRow]) -> list[dict[str, Any]]:
    """Render rows for JSON, with cents as decimals rounded to a hundredth of a cent.

    Args:
        rows: Aggregated usage rows.

    Returns:
        JSON-ready dicts.
    """
    result = []
    for row in rows:
        document = asdict(row)
        document["charged_cents"] = float(round(cents_from_units(document.pop("charged_units")), 4))
        api_rate = document.pop("api_rate_cents")
        document["api_rate_cents"] = None if api_rate is None else float(round(api_rate, 4))
        own_key_cost = document.pop("own_key_cost_cents")
        unknown = document.pop("calls_without_cost") > 0 or row.billing != BILLING_OWN_KEY
        # A part of the calls would read as the whole cost, so one unknown cost makes the row's unknown.
        document["own_key_cost_cents"] = None if unknown else float(round(own_key_cost, 4))
        savings = document.pop("cache_savings_cents")
        document["cache_savings_cents"] = None if savings is None else float(round(savings, 4))
        result.append(document)
    return result
