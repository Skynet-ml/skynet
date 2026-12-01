"""Keep one execution budget for each artifact and run its model calls through it (SKY-1050).

An artifact has no budget when it is created. The user sets a cap the first
time the page asks for a paid model call; the cap becomes the total of one
open execution budget that belongs to the caller. Every later call of the
artifact reserves against that budget through the protected dispatch, which
prices the call, reserves its maximum before the provider sees it and
settles the reported cost after it. There is no other billing path.

The budget counts its spend against the cap (``setup_in_total``) and stays
open: it has no job, so nothing stops its admission, and it holds no wallet
funds while no call runs.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ..storage.artifacts import ArtifactStore
from ..storage.models import BillingCustomerModel
from .budgets import AccountFundsError, BudgetConflictError, BudgetInsufficientError, BudgetService, BudgetSnapshot
from .data_policy import DataPolicy
from .model_dispatch import ModelHTTPResult, OpenRouterDispatcher
from .openrouter_quotes import fetch_endpoint_prices, price_text_request
from .operation_pricing import ChargePolicy, UnpricedOperationError, exact_nonnegative
from .runtime import BudgetRuntime
from .service import account_committed_cents, grant_cents

DEFAULT_CAP_CENTS = 500
# The wallet text of every model call of an artifact; AI help and the judge share it (SKY-1073).
LEDGER_DESCRIPTION = "Artifact: AI help"
# A call that waits on other calls of the same artifact gives up quickly; the
# page can try again, and a request thread does not stay blocked.
_WAIT_SECONDS = 10.0
# A rough count of prompt tokens for the low end of an estimate only; the
# reservation itself uses the byte bound of the priced request.
_BYTES_PER_TOKEN = 4


class BudgetNeededError(Exception):
    """Report a paid call on an artifact that has no budget yet."""


class CapReachedError(Exception):
    """Report a call that does not fit in the rest of the artifact's cap."""

    def __init__(self, spent_cents: int, cap_cents: int) -> None:
        """Keep the amounts that the chat card shows.

        Args:
            spent_cents: The spend against the cap, rounded up to a cent.
            cap_cents: The cap.
        """
        super().__init__("The artifact's budget cap is reached.")
        self.spent_cents = spent_cents
        self.cap_cents = cap_cents


@dataclass(frozen=True)
class ModelRoute:
    """The key, the charge policy and the data policy of one caller's model calls."""

    api_key: str
    policy: ChargePolicy
    data_policy: DataPolicy | None


@dataclass(frozen=True)
class BudgetState:
    """The cap of an artifact's budget and the spend against it."""

    cap_cents: int
    spent_cents: int


@dataclass(frozen=True)
class CostEstimate:
    """A cost range in cents for a number of calls of one prompt."""

    low_cents: int
    high_cents: int
    byok: bool


@dataclass(frozen=True)
class ModelAnswer:
    """The provider's answer to one call, and the budget after the call settled."""

    result: ModelHTTPResult
    text: str
    state: BudgetState


def creation_key(artifact_id: str) -> str:
    """Return the budget creation key of an artifact.

    Args:
        artifact_id: The artifact.

    Returns:
        A key that is stable across retries, so one artifact gets one budget.
    """
    return f"artifact:{artifact_id}"


def budget_state(snapshot: BudgetSnapshot) -> BudgetState:
    """Read the cap and the spend of a budget.

    Args:
        snapshot: The budget.

    Returns:
        The cap, and the spend against it rounded up to a cent.
    """
    return BudgetState(cap_cents=snapshot.total_cents, spent_cents=math.ceil(snapshot.limit_spent_cents))


def chat_body(model: str, prompt: str, max_tokens: int) -> dict[str, Any]:
    """Build the chat request of one call.

    Args:
        model: The exact provider/model slug.
        prompt: The user message.
        max_tokens: The output limit.

    Returns:
        The request body.
    """
    return {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens}


def has_funds(engine: Engine, username: str) -> bool:
    """Tell whether the account has funds above its commitments, the test that creating a budget makes.

    The first call of an artifact uses it, so an empty wallet gets the no
    credit error and not a cap question that cannot succeed. Creating the
    budget repeats the test under the wallet lock and stays the authority.

    Args:
        engine: The billing database.
        username: The account.

    Returns:
        True when the account has available funds.
    """
    with Session(engine) as session:
        wallet = session.get(BillingCustomerModel, username)
        # A missing row or an unseeded grant reads the full grant, as the wallet lock seeds it.
        grant = grant_cents() if wallet is None or wallet.grant_remaining is None else int(wallet.grant_remaining)
        balance = 0 if wallet is None else int(wallet.balance_cents)
        return balance + grant > account_committed_cents(session, username)


def set_cap(
    service: BudgetService, artifacts: ArtifactStore, username: str, artifact_id: str, cap_cents: int
) -> BudgetState:
    """Create the artifact's budget with a cap, or raise the cap of its budget.

    The cap never falls: a stale raise from another tab that asks for less
    than the current cap changes nothing.

    Args:
        service: The budget ledger.
        artifacts: The artifact store; the caller checked that the artifact is the user's.
        username: The owner of the artifact and of the budget.
        artifact_id: The artifact.
        cap_cents: The new cap.

    Returns:
        The cap and the spend after the change.

    Raises:
        AccountFundsError: When the account has no funds for a new or a larger cap.
        BudgetConflictError: When the budget under the artifact's key is not an
            open, capped budget with no job that counts all its spend.
    """
    record = artifacts.get(username, artifact_id)
    key = creation_key(artifact_id)
    snapshot = (
        service.get(record.budget_id, username)
        if record.budget_id is not None
        else service.find_by_creation_key(username, key)
    )
    if snapshot is None:
        try:
            snapshot = service.create(username, cap_cents, idempotency_key=key, setup_in_total=True)
        except BudgetConflictError:
            # Another request created the budget with another cap first.
            snapshot = service.find_by_creation_key(username, key)
            if snapshot is None:
                raise
    # The owner can create a budget under the same key through the budget API;
    # only a budget that counts every call against its cap may serve the artifact.
    if snapshot.uncapped or not snapshot.setup_in_total or snapshot.job_id is not None or snapshot.state != "open":
        raise BudgetConflictError("The artifact's budget cannot cap its model calls.")
    if cap_cents > snapshot.total_cents:
        snapshot = service.update_total(snapshot.id, username, cap_cents, expected_revision=snapshot.revision)
    artifacts.set_budget(username, artifact_id, snapshot.id, snapshot.total_cents)
    return budget_state(snapshot)


def _answer_text(body: bytes) -> str:
    """Read the text of the first choice of a chat answer.

    Args:
        body: The provider's JSON answer.

    Returns:
        The text, or an empty string when the answer has none.
    """
    try:
        content = json.loads(body)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return ""
    return content if isinstance(content, str) else ""


def call_model(
    service: BudgetService,
    *,
    username: str,
    budget_id: str | None,
    route: ModelRoute,
    model: str,
    prompt: str,
    max_tokens: int,
    client: httpx.Client,
) -> ModelAnswer:
    """Run one model call through the protected dispatch on the artifact's budget.

    Args:
        service: The budget ledger.
        username: The caller, who owns the artifact and its budget.
        budget_id: The artifact's budget, or None when it has none.
        route: The caller's key and policies.
        model: The exact provider/model slug.
        prompt: The user message.
        max_tokens: The output limit.
        client: The provider transport.

    Returns:
        The provider's answer and the budget after the call settled.

    Raises:
        BudgetNeededError: When the artifact has no budget.
        CapReachedError: When the call's maximum does not fit in the rest of the cap.
        AccountFundsError: When the wallet cannot fund the call.
    """
    if budget_id is None:
        raise BudgetNeededError
    runtime = BudgetRuntime(
        service,
        username=username,
        budget_id=budget_id,
        generation=0,
        phase="setup",
        wait_timeout=_WAIT_SECONDS,
        description=LEDGER_DESCRIPTION,
    )
    dispatcher = OpenRouterDispatcher(
        runtime,
        api_key=route.api_key,
        model=model,
        role="agent",
        policy=route.policy,
        client=client,
        data_policy=route.data_policy,
    )
    try:
        result = dispatcher.dispatch("/chat/completions", chat_body(model, prompt, max_tokens))
    except AccountFundsError:
        raise
    except BudgetInsufficientError as error:
        state = budget_state(service.get(budget_id, username))
        raise CapReachedError(state.spent_cents, state.cap_cents) from error
    return ModelAnswer(result, _answer_text(result.body), budget_state(service.get(budget_id, username)))


def estimate(
    *, route: ModelRoute, model: str, prompt: str, max_tokens: int, rows: int, client: httpx.Client
) -> CostEstimate:
    """Estimate the cost of one call for each of a number of rows, with no paid call.

    The high end is the reservation bound of the priced request, the most
    one call can cost. The low end counts only the prompt at the cheapest
    endpoint. A BYOK call has no Skynet model fee, so it costs nothing here.

    Args:
        route: The caller's key and policies.
        model: The exact provider/model slug.
        prompt: The prompt of one row.
        max_tokens: The output limit of one call.
        rows: The number of calls.
        client: The transport for the free price catalog read.

    Returns:
        The range in cents.

    Raises:
        UnpricedOperationError: When the model has no verified pricing.
    """
    if route.policy.kind == "byok_model":
        return CostEstimate(low_cents=0, high_cents=0, byok=True)
    catalog = fetch_endpoint_prices(model, client=client)
    priced = price_text_request(chat_body(model, prompt, max_tokens), catalog, route.policy)
    high = math.ceil(priced.quote.maximum.total * rows)
    tokens = max(1, len(prompt.encode("utf-8")) // _BYTES_PER_TOKEN)
    rates = []
    for endpoint in catalog.get("endpoints") or []:
        pricing = endpoint.get("pricing") or {}
        base = pricing[0] if isinstance(pricing, list) and pricing else pricing
        if isinstance(base, dict) and base.get("prompt") is not None:
            try:
                rates.append(exact_nonnegative(base["prompt"]))
            except UnpricedOperationError:
                # The dispatch skips an endpoint with a bad price, so the low end does too.
                continue
    low = math.floor(route.policy.convert(min(rates) * tokens).total * rows) if rates else 0
    return CostEstimate(low_cents=min(low, high), high_cents=high, byok=False)
