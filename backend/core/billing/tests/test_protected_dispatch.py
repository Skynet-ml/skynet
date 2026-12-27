"""Prove final-request admission and exactly-once charging at the HTTP boundary."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from core.billing.budgets import AccountFundsError, BudgetService
from core.billing.byok_upstreams import resolve_upstream
from core.billing.model_dispatch import (
    BYOK_FUNDS_EXHAUSTED,
    FUNDS_BUSY,
    MANAGED_FUNDS_EXHAUSTED,
    OpenRouterDispatcher,
    mark_lm_prompt_cache,
    mark_prompt_cache,
    response_usage,
)
from core.billing.openrouter_quotes import price_text_request
from core.billing.operation_pricing import ChargePolicy, UnpricedOperationError, operation_quote
from core.billing.runtime import (
    BudgetRuntime,
    OperationCompletedError,
    PaidResult,
    ProviderFailedError,
    UsagePendingError,
)
from core.config import settings
from core.storage.models import Base, BillingCustomerModel, ExecutionOperationModel, ExecutionUsageEvidenceModel

CATALOG = {
    "id": "fixture/text",
    "endpoints": [
        {
            "tag": "fixture",
            "provider_name": "Fixture",
            "context_length": 1000,
            "max_completion_tokens": 1000,
            "pricing": {"prompt": "0.00001", "completion": "0.00002", "input_cache_write": "0.000015"},
        }
    ],
}
REQUEST = {"model": "fixture/text", "max_tokens": 100, "messages": [{"role": "user", "content": "hello"}]}


@pytest.fixture(autouse=True)
def _at_cost_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the usage markup to 1.0 so these tests check settlement arithmetic, not pricing policy."""
    monkeypatch.setattr(settings, "usage_markup", 1.0)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Engine]:
    """Keep wallet and operation evidence in a private test database."""
    engine = create_engine(f"sqlite:///{tmp_path / 'dispatch.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=100, grant_remaining=0)
        )
        session.commit()
    yield engine
    engine.dispose()


def _runtime(database: Engine, total: int = 50) -> BudgetRuntime:
    """Create a setup authority with real durable admission and settlement."""
    service = BudgetService(engine=database)
    budget = service.create("alice", total, idempotency_key="setup")
    return BudgetRuntime(service, username="alice", budget_id=budget.id, generation=0, phase="setup", wait_timeout=0)


def test_byok_model_and_sandbox_are_metered_separately(database: Engine) -> None:
    """Charge sandbox work while a BYOK model call settles for zero."""
    runtime = _runtime(database)
    byok = ChargePolicy("byok_model")
    runtime.execute(
        operation_quote({}, Decimal(0), byok, {}),
        byok,
        lambda: PaidResult(None, None, {}),
        operation_key="model",
        cost_kind="model",
        role="task",
    )
    sandbox = ChargePolicy("sandbox")
    runtime.execute(
        operation_quote({}, Decimal("0.01"), sandbox, {}),
        sandbox,
        lambda: PaidResult(None, Decimal("0.01"), {}),
        operation_key="sandbox",
        cost_kind="sandbox",
        role="runtime",
    )
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.setup_spent_cents == sandbox.convert(Decimal("0.01")).total
    assert snapshot.reserved_cents == 0


@pytest.mark.parametrize(
    ("error", "failure"),
    [
        (httpx.ConnectError("offline"), "provider"),
        (KeyboardInterrupt(), "interrupted"),
        (asyncio.CancelledError(), "interrupted"),
    ],
)
def test_byok_exception_releases_hold_with_failure_kind(database: Engine, error: BaseException, failure: str) -> None:
    """Record the failure kind when a zero-fee dispatch fails."""
    runtime = _runtime(database)
    policy = ChargePolicy("byok_model")

    def dispatch() -> PaidResult:
        """Raise the requested failure."""
        raise error

    with pytest.raises(type(error)):
        runtime.execute(
            operation_quote({}, Decimal(0), policy, {}), policy, dispatch, operation_key="model", cost_kind="model"
        )
    with Session(database) as session:
        assert session.scalars(select(ExecutionUsageEvidenceModel)).one().evidence == {"failure": failure}
    assert runtime.service.get(runtime.budget_id, "alice").reserved_cents == 0


def test_byok_settlement_failure_preserves_provider_usage(database: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retain successful provider usage when initial settlement fails."""
    runtime = _runtime(database)
    policy = ChargePolicy("byok_model")
    settle = runtime.service.settle
    calls = 0

    def fail_once(*args, **kwargs):
        """Fail the first settlement before persisting it."""
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("settlement failed")
        return settle(*args, **kwargs)

    monkeypatch.setattr(runtime.service, "settle", fail_once)
    with pytest.raises(RuntimeError, match="settlement failed"):
        runtime.execute(
            operation_quote({}, Decimal(0), policy, {}),
            policy,
            lambda: PaidResult("ok", None, {"usage": {"prompt_tokens": 12}}),
            operation_key="model",
            cost_kind="model",
        )
    with Session(database) as session:
        assert session.scalars(select(ExecutionUsageEvidenceModel)).one().evidence == {
            "usage": {"prompt_tokens": 12},
            "failure": "provider",
        }
    assert runtime.service.get(runtime.budget_id, "alice").reserved_cents == 0


def test_openrouter_byok_anthropic_prompt_is_cacheable(database: Engine) -> None:
    """Mark an Anthropic BYOK prompt before sending it to OpenRouter."""
    sent: list[dict] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the routed request and return a successful response."""
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": []})

    model = "anthropic/claude-sonnet-5"
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            _runtime(database),
            api_key="private",
            model=model,
            role="task",
            policy=ChargePolicy("byok_model"),
            client=client,
        )
        dispatcher.dispatch("/chat/completions", {"model": model, "messages": [{"role": "system", "content": "hello"}]})
    assert sent[0]["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_custom_byok_does_not_mark_prompt_cache(database: Engine) -> None:
    """Do not send Anthropic cache controls to custom endpoints."""
    sent: list[dict] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the routed request."""
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": []})

    model = "anthropic/claude"
    upstream = resolve_upstream({"name": "openai/anthropic/claude", "base_url": "https://example.com/v1"})
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            _runtime(database),
            api_key="private",
            model=model,
            role="task",
            policy=ChargePolicy("byok_model"),
            client=client,
            upstream=upstream,
        )
        dispatcher.dispatch("/chat/completions", {"model": model, "messages": [{"role": "system", "content": "hello"}]})
    assert sent[0]["messages"][0]["content"] == "hello"


def test_native_anthropic_does_not_mark_prompt_cache(database: Engine) -> None:
    """Never add OpenRouter cache directives to the native Anthropic route."""
    sent = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the native request."""
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": []})

    model = "anthropic/claude"
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            _runtime(database),
            api_key="fixture",
            model=model,
            role="task",
            policy=ChargePolicy("byok_model"),
            client=client,
            upstream=resolve_upstream({"name": model}),
        )
        dispatcher.dispatch("/chat/completions", {"model": model, "messages": [{"role": "system", "content": "hello"}]})
    assert sent[0]["messages"][0]["content"] == "hello"


@pytest.mark.parametrize("usage", [None, {"cost": "bad"}, {"cost": -1}, {"cost": "NaN"}])
def test_byok_success_with_missing_or_invalid_usage_settles_zero(database: Engine, usage: object) -> None:
    """Settle a successful BYOK call even when usage is unavailable or malformed."""
    runtime = _runtime(database)

    def provider(request: httpx.Request) -> httpx.Response:
        """Return one success without valid provider-cost evidence."""
        body = {"id": "generation", "choices": []}
        if usage is not None:
            body["usage"] = usage
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="task",
            policy=ChargePolicy("byok_model"),
            client=client,
        )
        assert dispatcher.dispatch("/chat/completions", REQUEST).status == 200
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.reserved_cents == 0
    assert snapshot.pending_operations == 0
    assert snapshot.setup_spent_cents == 0
    with Session(database) as session:
        assert session.scalar(select(ExecutionOperationModel)).state == "settled"


def test_final_request_caps_include_cache_and_output_overrides() -> None:
    """Bind quotes after overrides and cover cache writes without billing the hold."""
    original = json.loads(json.dumps(REQUEST))
    policy = ChargePolicy("managed_model")
    first = price_text_request(original, CATALOG, policy)
    changed = price_text_request({**original, "max_tokens": 500}, CATALOG, policy)
    assert first.quote.maximum.total == Decimal("1.785")
    assert changed.quote.maximum.total == Decimal("2.625")
    assert first.quote.request_fingerprint != changed.quote.request_fingerprint
    assert first.body["provider"]["max_price"]["completion"] == 20
    assert "provider" not in original


@pytest.mark.parametrize(
    "extra",
    [
        {"max_tokens": None},
        {"plugins": [{"id": "web"}]},
        {"n": 2},
        {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": "https://example.com"}]}]},
        {"model": "other/model"},
        {"service_tier": "priority"},
    ],
)
def test_unbounded_requests_never_authorize_work(extra: dict) -> None:
    """Reject absent bounds or uncovered billable categories before dispatch."""
    with pytest.raises(UnpricedOperationError):
        price_text_request({**REQUEST, **extra}, CATALOG, ChargePolicy("managed_model"))


def test_paid_provider_failure_settles_and_is_not_replayed(database: Engine) -> None:
    """Charge measured usage on a failed response and reject duplicate physical dispatch."""
    runtime = _runtime(database)
    calls = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Assert the hold exists before the first byte reaches the fake provider."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        calls.append(request)
        assert runtime.service.get(runtime.budget_id, "alice").reserved_cents == Decimal("1.785")
        return httpx.Response(
            500, json={"id": "gen-one", "error": "failed after inference", "usage": {"cost": "0.004"}}
        )

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="judge",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        result = dispatcher.dispatch("/chat/completions", REQUEST)
    assert result.status == 500
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert len(calls) == 1
    assert snapshot.setup_spent_cents == Decimal("0.4")
    assert snapshot.billed_cents == 1
    assert snapshot.reserved_cents == 0


def test_each_physical_retry_has_separate_coverage_and_delivery_replay_is_deduplicated(database: Engine) -> None:
    """Reserve and settle each real retry while refusing a replay of either attempt."""
    runtime = _runtime(database)
    posts: list[httpx.Request] = []
    held_before_dispatch: list[Decimal] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Return measured usage for two separately admitted provider attempts."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        posts.append(request)
        held_before_dispatch.append(runtime.service.get(runtime.budget_id, "alice").reserved_cents)
        number = len(posts)
        return httpx.Response(
            503 if number == 1 else 200,
            json={
                "id": f"gen-{number}",
                "usage": {"cost": "0.004" if number == 1 else "0.002"},
                "choices": [{"message": {"content": "retry" if number == 1 else "OK"}}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="optimization",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        first = dispatcher.dispatch("/chat/completions", REQUEST, operation_key="logical-call", attempt=0)
        with pytest.raises(OperationCompletedError):
            dispatcher.dispatch("/chat/completions", REQUEST, operation_key="logical-call", attempt=0)
        second = dispatcher.dispatch("/chat/completions", REQUEST, operation_key="logical-call", attempt=1)
        with pytest.raises(OperationCompletedError):
            dispatcher.dispatch("/chat/completions", REQUEST, operation_key="logical-call", attempt=1)

    assert (first.status, second.status) == (503, 200)
    assert len(posts) == 2
    assert held_before_dispatch == [Decimal("1.785"), Decimal("1.785")]
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.setup_spent_cents == Decimal("0.6")
    assert snapshot.reserved_cents == 0
    with Session(database) as session:
        operations = session.scalars(select(ExecutionOperationModel).order_by(ExecutionOperationModel.attempt)).all()
    assert [(operation.attempt, operation.state) for operation in operations] == [(0, "settled"), (1, "settled")]


def test_insufficient_setup_never_sends_inference_and_remains_editable(database: Engine) -> None:
    """Leave the user able to add funds without silently truncating a request.

    Setup work is bounded by the wallet, not by the run's limit (SKY-925), so
    a 1-cent balance refuses a call bounded at about 3 cents.
    """
    with Session(database) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 1
        session.commit()
    runtime = _runtime(database)

    def provider(request: httpx.Request) -> httpx.Response:
        """Permit only free catalog retrieval when the operation is not covered."""
        assert request.method == "GET"
        return httpx.Response(200, json={"data": CATALOG})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="judge",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        with pytest.raises(AccountFundsError):
            dispatcher.dispatch("/chat/completions", REQUEST)
    assert runtime.service.get(runtime.budget_id, "alice").state == "open"


def test_missing_usage_remains_reserved_without_a_fake_zero_charge(database: Engine) -> None:
    """Keep a completed but unpriced response pending for later reconciliation."""
    runtime = _runtime(database)

    def provider(request: httpx.Request) -> httpx.Response:
        """Return a provider result whose charge is temporarily unavailable."""
        if request.url.path.endswith("/endpoints"):
            return httpx.Response(200, json={"data": CATALOG})
        if request.method == "GET":
            return httpx.Response(404)
        return httpx.Response(200, json={"id": "gen-pending", "choices": []})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="judge",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        with pytest.raises(UsagePendingError):
            dispatcher.dispatch("/chat/completions", REQUEST)
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.reserved_cents == Decimal("1.785")
    assert snapshot.setup_spent_cents == 0
    assert snapshot.pending_operations == 1
    with Session(database) as session:
        operation = session.scalar(select(ExecutionOperationModel))
        assert operation.provider_request_id == "gen-pending"
        assert operation.state == "pending"


def test_anthropic_stream_merges_final_cost_without_inventing_zero() -> None:
    """Read a generation identity from message-start and its cost from message-delta."""
    stream = b'data: {"type":"message_start","message":{"id":"gen-stream","usage":{"input_tokens":8}}}\n\ndata: {"type":"message_delta","usage":{"output_tokens":2,"cost":0.001}}\n\ndata: [DONE]\n'
    identity, usage = response_usage(stream, "text/event-stream")
    assert identity == "gen-stream"
    assert usage == {"input_tokens": 8, "output_tokens": 2, "cost": 0.001}


def test_usage_markup_applies_to_platform_paid_costs_but_not_byok(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mark up sandbox and managed dollars, each at its own rate, but do not charge BYOK model calls."""
    monkeypatch.setattr(settings, "usage_markup", 1.055)
    monkeypatch.setattr(settings, "sandbox_markup", 1.2)
    assert ChargePolicy("sandbox").convert(Decimal("0.01")).total == Decimal("1.2")
    assert ChargePolicy("managed_model").convert(Decimal("0.01")).total == Decimal("1.055")
    byok = ChargePolicy("byok_model").convert(Decimal("0.01"))
    assert byok.total == byok.wallet == Decimal(0)


def test_protected_hold_includes_the_usage_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reserve the marked-up worst case, and freeze the markup into the policy snapshot."""
    monkeypatch.setattr(settings, "usage_markup", 1.15)
    policy = ChargePolicy("managed_model")
    priced = price_text_request(json.loads(json.dumps(REQUEST)), CATALOG, policy)
    assert priced.quote.maximum.total == Decimal("1.785") * Decimal("1.15")
    assert policy.snapshot()["model_markup"] == "1.15"


def test_responses_dispatch_reserves_the_actual_protocol_body(database: Engine) -> None:
    """Cover native Responses output before sending and settle its nested final usage."""
    runtime = _runtime(database)
    calls = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Check the real dispatch body against the admitted Responses operation."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        calls.append(request)
        assert request.url.path == "/api/v1/responses"
        sent = json.loads(request.content)
        assert sent["input"] == [{"role": "user", "content": "Reply OK"}]
        assert sent["max_output_tokens"] == 1000
        assert "messages" not in sent
        assert "max_tokens" not in sent
        assert sent["provider"]["allow_fallbacks"] is False
        assert runtime.service.get(runtime.budget_id, "alice").reserved_cents > 0
        return httpx.Response(
            200,
            json={
                "id": "gen-responses",
                "status": "completed",
                "output": [],
                "usage": {"cost": "0.002"},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="task",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        response = dispatcher.dispatch(
            "/responses",
            {
                "model": "fixture/text",
                "input": [{"role": "user", "content": "Reply OK"}],
                "store": False,
            },
        )
    assert response.status == 200
    assert len(calls) == 1
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.setup_spent_cents == Decimal("0.2")
    assert snapshot.reserved_cents == 0


def test_failed_responses_stream_is_retryable_but_keeps_its_coverage(database: Engine) -> None:
    """Report a provider-failed response as retryable while its unconfirmed bill stays held."""
    runtime = _runtime(database)
    failed = {
        "type": "response.failed",
        "response": {"id": "gen-failed", "status": "failed", "error": {"message": "Upstream provider error"}},
    }
    stream = (
        'data: {"type":"response.created","response":{"id":"gen-failed","status":"in_progress"}}\n\n'
        f"data: {json.dumps(failed)}\n\ndata: [DONE]\n\n"
    ).encode()

    posts = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Serve the catalog, fail the first stream, and complete the retry."""
        if request.url.path.endswith("/endpoints"):
            return httpx.Response(200, json={"data": CATALOG})
        if request.method == "GET":
            return httpx.Response(404)
        posts.append(request)
        if len(posts) == 1:
            return httpx.Response(200, content=stream, headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200, json={"id": "gen-retry", "status": "completed", "output": [], "usage": {"cost": "0.001"}}
        )

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="task",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        with pytest.raises(ProviderFailedError, match="Upstream provider error"):
            dispatcher.dispatch(
                "/responses", {"model": "fixture/text", "input": [{"role": "user", "content": "hi"}], "stream": True}
            )
        retried = dispatcher.dispatch(
            "/responses", {"model": "fixture/text", "input": [{"role": "user", "content": "hi"}]}
        )
    assert retried.status == 200
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.pending_operations == 1
    assert snapshot.reserved_cents > 0
    with Session(database) as session:
        operation = session.scalar(select(ExecutionOperationModel))
        assert operation.state == "pending"
        assert operation.provider_request_id == "gen-failed"


class _BrokenStream(httpx.SyncByteStream):
    """Yield part of a body, then fail the way a dropped connection does."""

    def __init__(self, first: bytes) -> None:
        """Keep the bytes to send before the failure.

        Args:
            first: The body bytes the provider sends before the connection drops.
        """
        self._first = first

    def __iter__(self) -> Iterator[bytes]:
        """Yield the first bytes, then raise a transport error.

        Yields:
            The body bytes received before the drop.
        """
        yield self._first
        raise httpx.ReadError("connection dropped")


def _responses_dispatcher(database: Engine, kind: str, answer: httpx.Response) -> tuple:
    """Build a dispatcher whose fake OpenRouter gives one fixed answer to every Responses call.

    Args:
        database: The private test database.
        kind: The charge policy kind of the route.
        answer: The provider answer for each inference request.

    Returns:
        The runtime, the dispatcher and the HTTP client to close.
    """
    runtime = _runtime(database)

    def provider(request: httpx.Request) -> httpx.Response:
        """Serve the price catalog and give the fixed answer to inference."""
        if request.url.path.endswith("/endpoints"):
            return httpx.Response(200, json={"data": CATALOG})
        if request.method == "GET":
            return httpx.Response(404)
        return answer

    client = httpx.Client(transport=httpx.MockTransport(provider))
    dispatcher = OpenRouterDispatcher(
        runtime, api_key="private", model="fixture/text", role="task", policy=ChargePolicy(kind), client=client
    )
    return runtime, dispatcher, client


@pytest.mark.parametrize("kind", ["managed_model", "byok_model"])
@pytest.mark.parametrize(
    ("status", "body"),
    [
        (404, {"error": {"message": "No endpoints found that support tool use.", "code": 404}}),
        (429, {"error": {"message": "Rate limited", "code": 429}}),
        (500, {"error": {"message": "Internal server error", "code": 500}}),
    ],
)
def test_responses_provider_error_is_a_refusal(database: Engine, kind: str, status: int, body: dict) -> None:
    """Release the hold and pass on the provider's own error when a Responses call is refused.

    Args:
        database: The private test database.
        kind: The charge policy kind of the route.
        status: The provider's error status.
        body: The provider's error body, with no response id and no usage.
    """
    runtime, dispatcher, client = _responses_dispatcher(database, kind, httpx.Response(status, json=body))
    with client:
        result = dispatcher.dispatch(
            "/responses", {"model": "fixture/text", "input": [{"role": "user", "content": "hi"}]}
        )
    assert result.status == status
    assert json.loads(result.body) == body
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert (snapshot.billed_cents, snapshot.reserved_cents, snapshot.pending_operations) == (0, 0, 0)
    with Session(database) as session:
        assert session.scalars(select(ExecutionOperationModel.state)).one() == "released"


def test_responses_stream_error_is_a_refusal(database: Engine) -> None:
    """Release the hold and pass on the raw event stream when a streamed Responses call is refused."""
    content = b'data: {"type":"error","error":{"message":"Rate limited"}}\n\n'
    answer = httpx.Response(429, content=content, headers={"content-type": "text/event-stream"})
    runtime, dispatcher, client = _responses_dispatcher(database, "managed_model", answer)
    with client:
        result = dispatcher.dispatch(
            "/responses", {"model": "fixture/text", "input": [{"role": "user", "content": "hi"}], "stream": True}
        )
    assert result.status == 429
    assert result.content_type == "text/event-stream"
    assert result.body == content
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert (snapshot.billed_cents, snapshot.reserved_cents, snapshot.pending_operations) == (0, 0, 0)
    with Session(database) as session:
        assert session.scalars(select(ExecutionOperationModel.state)).one() == "released"
        assert session.scalars(select(ExecutionUsageEvidenceModel)).one().evidence["failure"] == "Rate limited"


def test_responses_error_with_a_dropped_connection_stays_interrupted(database: Engine) -> None:
    """Keep the coverage of a Responses error answer whose connection dropped before the body ended."""
    answer = httpx.Response(
        429, stream=_BrokenStream(b'{"error": {"message"'), headers={"content-type": "application/json"}
    )
    runtime, dispatcher, client = _responses_dispatcher(database, "managed_model", answer)
    with client, pytest.raises(UsagePendingError):
        dispatcher.dispatch("/responses", {"model": "fixture/text", "input": [{"role": "user", "content": "hi"}]})
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.pending_operations == 1
    assert snapshot.reserved_cents > 0
    with Session(database) as session:
        assert session.scalars(select(ExecutionOperationModel.state)).one() == "pending"


def test_incomplete_successful_responses_answer_stays_interrupted(database: Engine) -> None:
    """Keep the coverage of a 200 Responses answer that never reached a terminal status."""
    answer = httpx.Response(200, json={"status": "in_progress", "output": []})
    runtime, dispatcher, client = _responses_dispatcher(database, "managed_model", answer)
    with client, pytest.raises(UsagePendingError):
        dispatcher.dispatch("/responses", {"model": "fixture/text", "input": [{"role": "user", "content": "hi"}]})
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.pending_operations == 1
    assert snapshot.reserved_cents > 0
    with Session(database) as session:
        assert session.scalars(select(ExecutionOperationModel.state)).one() == "pending"


def test_responses_data_policy_refusal_names_the_setting_and_releases_the_hold(database: Engine) -> None:
    """Turn OpenRouter's data-policy 404 on a Responses call into guidance, with no charge."""
    runtime = _runtime(database)
    sent = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Serve the price catalog and refuse inference for the data policy."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        sent.append(json.loads(request.content))
        return httpx.Response(
            404,
            json={"error": {"message": "No endpoints found matching your data policy. Configure: openrouter.ai"}},
        )

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="task",
            policy=ChargePolicy("managed_model"),
            client=client,
            data_policy="zdr",
        )
        result = dispatcher.dispatch(
            "/responses", {"model": "fixture/text", "input": [{"role": "user", "content": "hi"}]}
        )
    assert sent[0]["provider"]["zdr"] is True
    assert result.status == 404
    error = json.loads(result.body)["error"]
    assert error["type"] == "data_policy_unavailable"
    assert "openrouter.ai" not in error["message"]
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert (snapshot.billed_cents, snapshot.reserved_cents, snapshot.pending_operations) == (0, 0, 0)
    with Session(database) as session:
        assert session.scalars(select(ExecutionOperationModel.state)).one() == "released"


def _refusing_dispatcher(database: Engine, kind: str, headers: dict[str, str], calls: list) -> tuple:
    """Build a dispatcher whose fake OpenRouter answers every inference with 402."""
    runtime = _runtime(database)

    def provider(request: httpx.Request) -> httpx.Response:
        """Serve the price catalog and refuse inference for lack of credits."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        calls.append(request)
        body = {"error": {"code": 402, "message": "Your account or API key has insufficient credits"}}
        return httpx.Response(402, json=body, headers=headers)

    client = httpx.Client(transport=httpx.MockTransport(provider))
    dispatcher = OpenRouterDispatcher(
        runtime, api_key="private", model="fixture/text", role="task", policy=ChargePolicy(kind), client=client
    )
    return runtime, dispatcher, client


@pytest.mark.parametrize(
    ("kind", "headers", "code"),
    [
        ("managed_model", {}, MANAGED_FUNDS_EXHAUSTED),
        ("byok_model", {}, BYOK_FUNDS_EXHAUSTED),
        ("managed_model", {"Retry-After": "5"}, FUNDS_BUSY),
    ],
)
def test_funds_refusal_is_named_uncharged_and_not_resent(
    database: Engine, monkeypatch: pytest.MonkeyPatch, kind: str, headers: dict, code: str
) -> None:
    """A 402 says which funds ran out, costs nothing, and later retries never reach OpenRouter."""
    alerts: list[str] = []
    monkeypatch.setattr("core.billing.model_dispatch.notify_managed_refusal", alerts.append)
    calls: list = []
    runtime, dispatcher, client = _refusing_dispatcher(database, kind, headers, calls)
    with client:
        first = dispatcher.dispatch("/chat/completions", REQUEST)
        second = dispatcher.dispatch("/chat/completions", REQUEST, attempt=1)
    assert first.status == second.status == 402
    assert json.loads(first.body)["error"]["type"] == code
    assert second.body == first.body
    assert len(calls) == 1
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.billed_cents == 0
    assert snapshot.reserved_cents == 0
    assert alerts == (["fixture/text"] if code == MANAGED_FUNDS_EXHAUSTED else [])


@pytest.mark.parametrize(
    ("kind", "headers", "code"),
    [
        ("managed_model", {}, MANAGED_FUNDS_EXHAUSTED),
        ("byok_model", {}, BYOK_FUNDS_EXHAUSTED),
        ("managed_model", {"Retry-After": "3"}, FUNDS_BUSY),
    ],
)
def test_responses_funds_refusal_is_named_uncharged_and_not_resent(
    database: Engine, monkeypatch: pytest.MonkeyPatch, kind: str, headers: dict, code: str
) -> None:
    """A Responses 402 says which funds ran out, costs nothing, and the retry never reaches OpenRouter.

    Args:
        database: The private test database.
        monkeypatch: Replaces the managed refusal alert with a list.
        kind: The charge policy kind of the route.
        headers: The provider's 402 answer headers.
        code: The expected relay error type.
    """
    alerts: list[str] = []
    monkeypatch.setattr("core.billing.model_dispatch.notify_managed_refusal", alerts.append)
    calls: list = []
    runtime, dispatcher, client = _refusing_dispatcher(database, kind, headers, calls)
    request = {"model": "fixture/text", "input": [{"role": "user", "content": "hi"}]}
    with client:
        first = dispatcher.dispatch("/responses", request)
        second = dispatcher.dispatch("/responses", request, attempt=1)
    assert first.status == second.status == 402
    assert json.loads(first.body)["error"]["type"] == code
    assert second.body == first.body
    assert len(calls) == 1
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert (snapshot.billed_cents, snapshot.reserved_cents, snapshot.pending_operations) == (0, 0, 0)
    assert alerts == (["fixture/text"] if code == MANAGED_FUNDS_EXHAUSTED else [])
    with Session(database) as session:
        assert session.scalars(select(ExecutionOperationModel.state)).one() == "released"


def test_funds_refusal_hold_expires(database: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once the hold lapses the route asks OpenRouter again."""
    calls: list = []
    clock = [1000.0]
    monkeypatch.setattr("core.billing.model_dispatch.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("core.billing.model_dispatch.notify_managed_refusal", lambda model: None)
    _, dispatcher, client = _refusing_dispatcher(database, "managed_model", {"Retry-After": "5"}, calls)
    with client:
        dispatcher.dispatch("/chat/completions", REQUEST)
        clock[0] += 6
        dispatcher.dispatch("/chat/completions", REQUEST, attempt=1)
    assert len(calls) == 2


def test_anthropic_chat_prefix_is_marked_cacheable() -> None:
    """Break the cache after the system prompt and after the demos before the final turn."""
    body = {
        "model": "anthropic/claude-sonnet-5",
        "messages": [
            {"role": "system", "content": "instructions"},
            {"role": "user", "content": "demo question"},
            {"role": "assistant", "content": [{"type": "text", "text": "demo answer"}]},
            {"role": "user", "content": "real question"},
        ],
    }
    marked = mark_prompt_cache("/chat/completions", body)["messages"]
    assert marked[0]["content"] == [{"type": "text", "text": "instructions", "cache_control": {"type": "ephemeral"}}]
    assert marked[1]["content"] == "demo question"
    assert marked[2]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert marked[3]["content"] == "real question"
    assert body["messages"][0]["content"] == "instructions"


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/chat/completions", {"model": "openai/gpt-5", "messages": [{"role": "system", "content": "x"}]}),
        ("/messages", {"model": "anthropic/claude-sonnet-5", "messages": [{"role": "user", "content": "x"}]}),
        (
            "/chat/completions",
            {
                "model": "anthropic/claude-sonnet-5",
                "messages": [
                    {
                        "role": "system",
                        "content": [{"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}],
                    }
                ],
            },
        ),
    ],
)
def test_prompt_cache_leaves_other_requests_alone(path: str, body: dict) -> None:
    """Skip providers that cache on their own, other protocols, and callers that placed breakpoints."""
    assert mark_prompt_cache(path, body) is body


_TOOL_STEP = [
    {"role": "system", "content": "instructions"},
    {"role": "user", "content": "question"},
    {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
    {"role": "tool", "content": "result", "tool_call_id": "c1"},
]


def _breakpoints(messages: list) -> list[int]:
    """List the indexes of the messages that carry a cache breakpoint.

    Args:
        messages: Chat messages, possibly marked.

    Returns:
        The indexes, in order.
    """
    return [
        index
        for index, message in enumerate(messages)
        if isinstance(message.get("content"), list)
        and any(isinstance(part, dict) and "cache_control" in part for part in message["content"])
    ]


def test_dispatcher_cache_marks_stay_as_they_were_on_a_tool_step() -> None:
    """The dispatcher keeps its own rule: no walk-back, so a text-less call before the last turn stays unmarked."""
    marked = mark_prompt_cache("/chat/completions", {"model": "anthropic/claude-sonnet-5", "messages": _TOOL_STEP})

    assert _breakpoints(marked["messages"]) == [0]
    assert marked["messages"][1:] == _TOOL_STEP[1:]


def test_lm_prompt_cache_walks_back_past_a_text_less_tool_call() -> None:
    """An agent's tool step puts the second breakpoint on the user message, never on the call or the tool result."""
    marked = mark_lm_prompt_cache("litellm_proxy/anthropic/claude-sonnet-5", _TOOL_STEP)

    assert _breakpoints(marked) == [0, 1]
    assert marked[1]["content"] == [{"type": "text", "text": "question", "cache_control": {"type": "ephemeral"}}]
    assert marked[2:] == _TOOL_STEP[2:]
    assert _TOOL_STEP[1]["content"] == "question"


def test_lm_prompt_cache_marks_the_last_text_part_of_list_content() -> None:
    """List content keeps its parts and gets the breakpoint on its last text part."""
    messages = [
        {"role": "system", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}, {"type": "text", "text": "q"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "reply"}]},
        {"role": "user", "content": "next"},
    ]

    marked = mark_lm_prompt_cache("openrouter/anthropic/claude-sonnet-5", messages)

    assert _breakpoints(marked) == [0, 2]
    assert marked[0]["content"][0] == {"type": "text", "text": "a"}
    assert marked[0]["content"][1]["cache_control"] == {"type": "ephemeral"}


def test_lm_prompt_cache_never_sets_more_than_four_breakpoints() -> None:
    """A long agent history with many system and tool messages still gets at most four breakpoints (Anthropic's limit)."""
    messages: list[dict] = []
    for step in range(30):
        messages += [
            {"role": "system", "content": f"note {step}"},
            {"role": "user", "content": f"q{step}"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{step}"}]},
            {"role": "tool", "content": "r", "tool_call_id": f"c{step}"},
        ]

    marked = mark_lm_prompt_cache("litellm_proxy/anthropic/claude-sonnet-5", messages)

    assert 1 <= len(_breakpoints(marked)) <= 4
    assert all(marked[index]["role"] in ("system", "user", "assistant") for index in _breakpoints(marked))


def test_lm_prompt_cache_puts_no_breakpoint_on_an_empty_system_message() -> None:
    """Anthropic rejects a breakpoint on an empty text block, so an empty system message stays as it is."""
    messages = [
        {"role": "system", "content": ""},
        {"role": "user", "content": "q"},
        {"role": "user", "content": "next"},
    ]

    marked = mark_lm_prompt_cache("litellm_proxy/anthropic/claude-sonnet-5", messages)

    assert marked[0] == {"role": "system", "content": ""}
    assert _breakpoints(marked) == [1]


def test_lm_prompt_cache_leaves_a_call_with_its_own_breakpoints_alone() -> None:
    """A caller that placed its own breakpoints keeps them, so the four-breakpoint limit holds."""
    messages = [
        {"role": "system", "content": [{"type": "text", "text": "a", "cache_control": {"type": "ephemeral"}}]},
        {"role": "user", "content": "q"},
        {"role": "user", "content": "next"},
    ]

    assert mark_lm_prompt_cache("litellm_proxy/anthropic/claude-sonnet-5", messages) is messages


@pytest.mark.parametrize("model", ["litellm_proxy/anthropic/claude-sonnet-5", "openrouter/anthropic/claude-sonnet-5"])
def test_lm_prompt_cache_marks_the_gateway_and_openrouter_routes(model: str) -> None:
    """An LM on the managed gateway or on OpenRouter gets the dispatcher's breakpoints."""
    messages = [{"role": "system", "content": "instructions"}, {"role": "user", "content": "hi"}]

    marked = mark_lm_prompt_cache(model, messages)

    assert marked[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert messages[0]["content"] == "instructions"


@pytest.mark.parametrize(
    "model",
    [
        "anthropic/claude-sonnet-5",
        "openai/anthropic/claude",
        "litellm_proxy/openai/gpt-5",
        "openrouter/openai/gpt-5",
        "scripted",
    ],
)
def test_lm_prompt_cache_leaves_other_routes_alone(model: str) -> None:
    """A native key, a custom endpoint and a model that caches on its own stay unmarked, as in the dispatcher."""
    messages = [{"role": "system", "content": "instructions"}, {"role": "user", "content": "hi"}]

    assert mark_lm_prompt_cache(model, messages) is messages


def test_dispatch_sends_and_reserves_the_marked_body(database: Engine) -> None:
    """Price and send the cacheable body so the reservation covers exactly what the provider saw."""
    runtime = _runtime(database)
    catalog = {**CATALOG, "id": "anthropic/claude-sonnet-5"}
    sent = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Record the final body the relay sends."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": catalog})
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "gen-cache", "usage": {"cost": "0.001"}})

    request = {
        "model": "anthropic/claude-sonnet-5",
        "max_tokens": 100,
        "messages": [{"role": "system", "content": "instructions"}, {"role": "user", "content": "hello"}],
    }
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="anthropic/claude-sonnet-5",
            role="task",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        result = dispatcher.dispatch("/chat/completions", request)
    assert result.status == 200
    assert sent[0]["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.parametrize("kind", ["byok_model", "managed_model"])
def test_half_a_character_in_the_history_does_not_stop_the_next_call(
    database: Engine, kind: Literal["byok_model", "managed_model"]
) -> None:
    """An earlier paid answer with half a character goes back to the provider as ``?``; other text is unchanged."""
    sent: list[bytes] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Keep the bytes the provider reads."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        sent.append(request.content)
        return httpx.Response(200, json={"id": "gen-half", "usage": {"cost": "0.001"}})

    def body(text: str) -> dict[str, Any]:
        """Build a call whose history holds the text."""
        return {"model": "fixture/text", "max_tokens": 100, "messages": [{"role": "assistant", "content": text}]}

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            _runtime(database),
            api_key="private",
            model="fixture/text",
            role="task",
            policy=ChargePolicy(kind),
            client=client,
        )
        assert dispatcher.dispatch("/chat/completions", body("cut \ud83d")).status == 200
        assert dispatcher.dispatch("/chat/completions", body("שלום 😀 \x00")).status == 200
    assert json.loads(sent[0])["messages"][0]["content"] == "cut ?"
    assert json.loads(sent[1])["messages"][0]["content"] == "שלום 😀 \x00"
    # The exact bytes httpx builds for ``json=``, so the provider's prompt cache still matches.
    assert sent[1] == httpx.Request("POST", "https://x.test", json=json.loads(sent[1])).content


def test_dispatch_passes_the_box_tag_to_admission(database: Engine) -> None:
    """The ``box`` and ``for_box`` usage tags tell the runtime which pinned boxes the call holds up (SKY-647)."""
    runtime = _runtime(database)
    boxes: list[tuple[str | None, str | None]] = []
    execute = runtime.execute

    def admitted(*args: Any, **kwargs: Any) -> Any:
        """Record the boxes that admission sees, then admit as usual."""
        boxes.append((kwargs.get("box"), kwargs.get("for_box")))
        return execute(*args, **kwargs)

    runtime.execute = admitted  # type: ignore[method-assign]

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer with measured usage."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        return httpx.Response(200, json={"id": "gen-box", "usage": {"cost": "0.001"}, "choices": []})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="task",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        dispatcher.dispatch(
            "/chat/completions", REQUEST, protocol_headers={"x-app-usage-tags": '{"box":"b1","for_box":"b0"}'}
        )
        dispatcher.dispatch("/chat/completions", REQUEST)
    assert boxes == [("b1", "b0"), (None, None)]


def test_dispatch_records_usage_tags_and_latency_without_forwarding_them(database: Engine) -> None:
    """Keep a call's attribution tags in its evidence and out of the provider request."""
    runtime = _runtime(database)
    sent: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer with measured usage and remember what reached the provider."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        sent.append(request)
        return httpx.Response(200, json={"id": "gen-tags", "usage": {"cost": "0.001"}, "choices": []})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        dispatcher = OpenRouterDispatcher(
            runtime,
            api_key="private",
            model="fixture/text",
            role="task",
            policy=ChargePolicy("managed_model"),
            client=client,
        )
        dispatcher.dispatch(
            "/chat/completions",
            REQUEST,
            protocol_headers={"x-skynet-usage-tags": '{"stage":"training","candidate":"3","role":"judge"}'},
        )
    assert "x-skynet-usage-tags" not in sent[0].headers
    with Session(database) as session:
        evidence = session.scalars(select(ExecutionUsageEvidenceModel)).one().evidence
    assert evidence["tags"] == {"stage": "training", "candidate": "3"}
    assert isinstance(evidence["latency_ms"], int)
