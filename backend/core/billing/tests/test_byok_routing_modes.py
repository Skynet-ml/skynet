"""Tests for the BYOK key routing modes (SKY-959).

Covers the route plan the vault builds for each mode (prefer, required, BYOK
only, exclusive and fallback), the refused flag pairs, the candidate list the
bridge attaches to a model config, and the gateway: a prefer key that fails
with an auth error moves the call to the managed route, a required or BYOK
only key never does, and a broken stream never switches. The vault uses an
in-memory SQLite engine; the gateway uses a funded SQLite ledger and a mock
provider transport, so no network call is made.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.billing.budgets import (
    AccountFundsError,
    BudgetConflictError,
    BudgetFencedError,
    BudgetFundingLostError,
    BudgetInFlightError,
    BudgetService,
)
from core.billing.byok_bridge import (
    BYOK_ROUTES_KEY,
    ByokRoutes,
    _managed_model,
    attach_byok_routes,
    inject_byok_connections,
    resolve_byok_model_config,
)
from core.billing.byok_vault import ProviderKeyVault, RoutePlan
from core.billing.model_gateway import ROUTE_KEY, ModelGateway
from core.billing.operation_pricing import OperationQuote, UnpricedOperationError
from core.billing.runtime import BudgetRuntime
from core.billing.signals import BudgetReached
from core.config import settings
from core.models.common import ModelConfig
from core.storage.models import Base, BillingCustomerModel, BillingProviderKeyModel, ExecutionOperationModel

USER = "u@x.com"
MANAGED_KEY = "managed-openrouter-key"
CATALOG = {
    "id": "openai/fixture/text",
    "endpoints": [
        {
            "tag": "fixture",
            "provider_name": "Fixture",
            "context_length": 1000,
            "max_completion_tokens": 4096,
            "pricing": {"prompt": "0.00001", "completion": "0.00002"},
        }
    ],
}


@pytest.fixture(autouse=True)
def _vault_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure a real Fernet vault key, a fixed address and a passing verify probe."""
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode("utf-8")))
    monkeypatch.setattr(settings, "usage_markup", 1.0)
    monkeypatch.setattr("core.billing.byok_vault._pinned_address", lambda *args, **kwargs: "8.8.8.8")
    # Only the vault's key probe calls the module-level ``httpx.get``; the gateway
    # reads its catalog through its own client, which the tests mock separately.
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: SimpleNamespace(status_code=200, is_success=True))


@pytest.fixture
def vault() -> Iterator[ProviderKeyVault]:
    """Yield a vault on an in-memory SQLite engine with the billing tables."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield ProviderKeyVault(engine=engine)
    engine.dispose()


def _add(vault: ProviderKeyVault, secret: str, **flags: bool) -> str:
    """Add one OpenAI key with the given routing flags and return its id.

    Args:
        vault: The vault under test.
        secret: Fake plaintext key.
        **flags: Routing mode flags for the key.

    Returns:
        The new key id.
    """
    return vault.add_key(USER, "openai", secret, **flags).id


def _mark_unverified(vault: ProviderKeyVault, key_id: str) -> None:
    """Store a key as unverified, as a row saved before the verified-only rule can be.

    Args:
        vault: The vault under test.
        key_id: The key to change.
    """
    with Session(vault._engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert row is not None
        row.status = "unverified"
        session.commit()


def _plan(vault: ProviderKeyVault, *, verified_only: bool = False) -> RoutePlan:
    """Return the route plan the vault resolves for the OpenAI provider.

    Args:
        vault: The vault under test.
        verified_only: Require verified keys.

    Returns:
        The resolved plan.
    """
    resolved = vault.resolve_connection(USER, "openai", verified_only=verified_only)
    assert resolved is not None
    assert resolved.plan is not None
    return resolved.plan


def test_prefer_keys_come_first_then_the_managed_route(vault: ProviderKeyVault) -> None:
    """With every flag off, the plan tries the keys in order and then allows the managed route."""
    _add(vault, "sk-test-aaaa1111")
    _add(vault, "sk-test-bbbb2222")
    plan = _plan(vault)
    assert [key.secret for key in plan.keys] == ["sk-test-aaaa1111", "sk-test-bbbb2222"]
    assert plan.managed is True
    assert plan.fallbacks == ()


@pytest.mark.parametrize("flag", ["is_required", "is_exclusive"])
def test_required_and_exclusive_forbid_the_managed_route(vault: ProviderKeyVault, flag: str) -> None:
    """One enabled key with a strict mode keeps the whole provider off the managed route."""
    _add(vault, "sk-test-aaaa1111")
    _add(vault, "sk-test-bbbb2222", **{flag: True})
    plan = _plan(vault)
    assert [key.secret for key in plan.keys] == ["sk-test-aaaa1111", "sk-test-bbbb2222"]
    assert plan.managed is False


def test_a_disabled_strict_key_does_not_forbid_the_managed_route(vault: ProviderKeyVault) -> None:
    """A key that is turned off has no say in the route."""
    _add(vault, "sk-test-aaaa1111")
    strict = _add(vault, "sk-test-bbbb2222", is_required=True)
    vault.update_key(USER, strict, disabled=True)
    plan = _plan(vault)
    assert [key.secret for key in plan.keys] == ["sk-test-aaaa1111"]
    assert plan.managed is True


def _store_byok_only(vault: ProviderKeyVault, key_id: str) -> None:
    """Write the old BYOK only flag, which Settings can no longer set, on a stored key.

    Args:
        vault: The provider-key vault.
        key_id: Id of the key to change.
    """
    with Session(vault._engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert row is not None
        row.is_byok_only = True
        session.commit()


def test_a_stored_byok_only_flag_still_forbids_the_managed_route(vault: ProviderKeyVault) -> None:
    """A key that kept the old BYOK only flag acts like a required key."""
    _add(vault, "sk-test-aaaa1111")
    _store_byok_only(vault, _add(vault, "sk-test-bbbb2222"))
    assert _plan(vault).managed is False


@pytest.mark.parametrize("mode", ["is_required", "is_exclusive"])
def test_a_mode_change_clears_a_stored_byok_only_flag(vault: ProviderKeyVault, mode: str) -> None:
    """Any mode change clears the old flag, so turning the mode off brings back the managed route."""
    key_id = _add(vault, "sk-test-aaaa1111")
    _store_byok_only(vault, key_id)
    change: dict[str, Any] = {mode: False}
    assert vault.update_key(USER, key_id, **change).is_byok_only is False
    assert _plan(vault).managed is True


def _store_fallback(vault: ProviderKeyVault, key_id: str) -> None:
    """Write the old fallback flag, which Settings can no longer set, on a stored key.

    Args:
        vault: The provider-key vault.
        key_id: Id of the key to change.
    """
    with Session(vault._engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert row is not None
        row.is_fallback = True
        session.commit()


def test_a_stored_fallback_flag_acts_like_a_plain_key(vault: ProviderKeyVault) -> None:
    """A key with the old fallback flag keeps its key order, and the plan has no fallbacks."""
    _store_fallback(vault, _add(vault, "sk-test-ffff0000"))
    _add(vault, "sk-test-aaaa1111")
    resolved = vault.resolve_connection(USER, "openai")
    assert resolved is not None
    assert resolved.secret == "sk-test-ffff0000"
    assert resolved.plan is not None
    assert [key.secret for key in resolved.plan.keys] == ["sk-test-ffff0000", "sk-test-aaaa1111"]
    assert resolved.plan.fallbacks == ()
    assert resolved.plan.managed is True


def test_the_plan_skips_unverified_later_keys(vault: ProviderKeyVault) -> None:
    """The run and its preflight plan the same keys: later keys must be verified in both."""
    _add(vault, "sk-test-aaaa1111")
    _mark_unverified(vault, _add(vault, "sk-test-bbbb2222"))
    assert [key.secret for key in _plan(vault, verified_only=True).keys] == ["sk-test-aaaa1111"]
    assert [key.secret for key in _plan(vault).keys] == ["sk-test-aaaa1111"]


def test_an_unverified_run_key_stays_in_the_run_plan(vault: ProviderKeyVault) -> None:
    """Without ``verified_only`` the run key keeps its old rule; it need not be verified."""
    _mark_unverified(vault, _add(vault, "sk-test-aaaa1111"))
    _add(vault, "sk-test-bbbb2222")
    assert [key.secret for key in _plan(vault).keys] == ["sk-test-aaaa1111", "sk-test-bbbb2222"]


@pytest.mark.parametrize("flag", ["is_exclusive"])
def test_a_strict_mode_clears_a_stored_fallback_flag(vault: ProviderKeyVault, flag: str) -> None:
    """The database still refuses a fallback flag next to a strict mode, so the vault clears the old flag."""
    key_id = _add(vault, "sk-test-aaaa1111")
    _store_fallback(vault, key_id)
    change: dict[str, Any] = {flag: True}
    view = vault.update_key(USER, key_id, **change)
    assert getattr(view, flag) is True
    with Session(vault._engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert row is not None
        assert row.is_fallback is False
        row.is_fallback = True
        with pytest.raises(IntegrityError):
            session.commit()


def test_a_mode_change_makes_a_saved_preflight_stale(vault: ProviderKeyVault) -> None:
    """A mode change bumps ``updated_at``, which the preflight fingerprint reads."""
    key_id = _add(vault, "sk-test-aaaa1111")

    def stamp() -> datetime:
        """Return the key's ``updated_at``."""
        with Session(vault._engine) as session:
            return session.get(BillingProviderKeyModel, key_id).updated_at

    before = stamp()
    view = vault.update_key(USER, key_id, is_required=True)
    assert view.is_required is True
    assert stamp() > before


def test_the_bridge_attaches_candidates_in_route_order(vault: ProviderKeyVault) -> None:
    """The model config carries every candidate: keys in key order, then managed, even a stored fallback key."""
    _add(vault, "sk-test-aaaa1111")
    _add(vault, "sk-test-bbbb2222")
    _store_fallback(vault, _add(vault, "sk-test-ffff0000"))
    payload = {"model_config": {"name": "openai/fixture/text", "token_source": "byok", "extra": {}}}
    inject_byok_connections(payload, username=USER, vault=vault)
    extra = payload["model_config"]["extra"]
    assert extra["api_key"] == "sk-test-aaaa1111"
    routes = extra[BYOK_ROUTES_KEY]
    assert [route.get("api_key") or route.get("model") for route in routes] == [
        "sk-test-aaaa1111",
        "sk-test-bbbb2222",
        "sk-test-ffff0000",
        "openai/fixture/text",
    ]
    assert routes[3]["managed"] is True


@pytest.mark.parametrize(
    ("name", "provider", "expected"),
    [
        ("xai/grok-4.7", "xai", "x-ai/grok-4.7"),
        ("mistral/mistral-large-2411", "mistral", "mistralai/mistral-large-2411"),
        ("anthropic/claude-sonnet-4-5-20250929", "anthropic", "anthropic/claude-sonnet-4.5"),
        ("anthropic/claude-3-5-haiku-latest", "anthropic", "anthropic/claude-3.5-haiku"),
        ("anthropic/claude-sonnet-4", "anthropic", "anthropic/claude-sonnet-4"),
        ("gemini/gemini-2.5-pro", "google", "google/gemini-2.5-pro"),
        ("openai/gpt-5", "openai", "openai/gpt-5"),
        ("openrouter/x-ai/grok-4.7", "openrouter", "x-ai/grok-4.7"),
        ("together_ai/meta-llama/Llama-3.3-70B-Instruct-Turbo", "together", None),
        ("fireworks_ai/accounts/fireworks/models/llama-v3p1-8b-instruct", "fireworks", None),
        ("meta_llama/Llama-4-Maverick-17B-128E-Instruct-FP8", "meta", None),
    ],
)
def test_the_managed_route_uses_the_openrouter_model_name(name: str, provider: str, expected: str | None) -> None:
    """The managed candidate names the model as OpenRouter does, or is left out with no known name."""
    assert _managed_model(name, provider, None) == expected


def test_the_bridge_adds_no_managed_route_without_an_openrouter_name(vault: ProviderKeyVault) -> None:
    """A host's model with no OpenRouter name gets its keys only."""
    vault.add_key(USER, "together", "sk-test-aaaa1111")
    vault.add_key(USER, "together", "sk-test-bbbb2222")
    name = "together_ai/meta-llama/Llama-3.3-70B-Instruct-Turbo"
    payload = {"model_config": {"name": name, "token_source": "byok", "extra": {}}}
    inject_byok_connections(payload, username=USER, vault=vault)
    routes = payload["model_config"]["extra"][BYOK_ROUTES_KEY]
    assert [route.get("api_key") for route in routes] == ["sk-test-aaaa1111", "sk-test-bbbb2222"]


def test_the_bridge_attaches_nothing_for_one_required_key(vault: ProviderKeyVault) -> None:
    """A single key with no managed route keeps the old config shape."""
    _add(vault, "sk-test-aaaa1111", is_required=True)
    payload = {"model_config": {"name": "openai/fixture/text", "token_source": "byok", "extra": {}}}
    inject_byok_connections(payload, username=USER, vault=vault)
    assert BYOK_ROUTES_KEY not in payload["model_config"]["extra"]


def test_the_bridge_ignores_a_vault_without_a_plan() -> None:
    """A stand-in vault that returns no plan gets the old single-key config."""
    resolved = SimpleNamespace(api_base=None, params={}, secret="sk-fixture", plan=None)
    vault = SimpleNamespace(resolve_connection=lambda *_: resolved)
    payload = {"model_config": {"name": "openai/fixture/text", "token_source": "byok", "extra": {}}}
    inject_byok_connections(payload, username=USER, vault=vault)
    assert payload["model_config"]["extra"] == {"api_key": "sk-fixture"}


def test_resolved_model_config_never_carries_the_candidates(vault: ProviderKeyVault) -> None:
    """A config for an in-process ``dspy.LM`` keeps only its own key."""
    _add(vault, "sk-test-aaaa1111")
    config = ModelConfig(name="openai/fixture/text", token_source="byok")
    resolved = resolve_byok_model_config(config, username=USER, vault=vault)
    assert resolved.extra["api_key"] == "sk-test-aaaa1111"
    assert BYOK_ROUTES_KEY not in resolved.extra


def test_attach_byok_routes_uses_verified_keys_for_a_prepared_payload(vault: ProviderKeyVault) -> None:
    """The preflight helper adds the candidates to a config that the credential step resolved."""
    _add(vault, "sk-test-aaaa1111")
    _mark_unverified(vault, _add(vault, "sk-test-bbbb2222"))
    payload = {
        "model_config": {
            "name": "openai/fixture/text",
            "token_source": "byok",
            "byok_provider": "openai",
            "extra": {"api_key": "sk-test-aaaa1111"},
        },
        "reflection_model_config": {"name": "openai/fixture/text", "token_source": "managed", "extra": {}},
    }
    attach_byok_routes(payload, username=USER, vault=vault)
    routes = payload["model_config"]["extra"][BYOK_ROUTES_KEY]
    assert [route.get("api_key") for route in routes] == ["sk-test-aaaa1111", None]
    assert BYOK_ROUTES_KEY not in payload["reflection_model_config"]["extra"]


def test_attach_byok_routes_leaves_a_config_with_no_resolved_key_alone() -> None:
    """A BYOK config that the credential step did not resolve is not read from the vault."""
    config = {"name": "openai/fixture/text", "token_source": "byok", "byok_provider": "openai", "extra": {}}
    payload = {"model_config": config}
    attach_byok_routes(payload, username=USER, vault=SimpleNamespace())
    assert payload == {"model_config": config}


@pytest.fixture
def gateway(tmp_path: Path) -> Iterator[ModelGateway]:
    """Start a gateway on a funded SQLite ledger in the setup phase."""
    engine = create_engine(f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username=USER, stripe_customer_id="fixture", balance_cents=50, grant_remaining=0)
        )
        session.commit()
    ledger = BudgetService(engine=engine)
    budget = ledger.create(USER, 20, idempotency_key="fixture")
    gateway = ModelGateway(BudgetRuntime(ledger, username=USER, budget_id=budget.id, generation=0, phase="setup"))
    yield gateway
    gateway.close()
    engine.dispose()


def _serve(gateway: ModelGateway, answer: Callable[[httpx.Request], httpx.Response]) -> list[httpx.Request]:
    """Send the gateway's provider traffic to ``answer`` and return the POSTs it sees.

    Args:
        gateway: The gateway under test.
        answer: Builds the provider reply for one POST.

    Returns:
        The list that collects every provider POST.
    """
    sent: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer catalog reads with the fixture catalog and record each model call."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        sent.append(request)
        return answer(request)

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    return sent


def _protect(gateway: ModelGateway, routes: list[dict]) -> tuple[dict, str]:
    """Protect a payload whose BYOK task model carries ``routes`` and return its route.

    Args:
        gateway: The gateway under test.
        routes: The candidate list the bridge would attach.

    Returns:
        The guest route and the protected payload as JSON.
    """
    payload = {
        "model_config": {
            "name": "openai/fixture/text",
            "token_source": "byok",
            "byok_provider": "openai",
            "extra": {"api_key": routes[0].get("api_key", ""), BYOK_ROUTES_KEY: ByokRoutes(routes)},
        }
    }
    protected = gateway.protect_payload(payload, managed_key=MANAGED_KEY)
    return protected["model_config"]["extra"][ROUTE_KEY], json.dumps(protected)


def _call(gateway: ModelGateway, route: dict) -> int:
    """Send one chat call through the route and return the answer status.

    Args:
        gateway: The gateway under test.
        route: The guest route.

    Returns:
        The HTTP status the guest gets.
    """
    body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}
    return gateway._routes[route["token"]].dispatch("/chat/completions", body).status


def _operations(gateway: ModelGateway) -> list[tuple[str, str]]:
    """Return each ledger operation's charge policy and state, in creation order.

    Args:
        gateway: The gateway under test.

    Returns:
        ``(policy kind, state)`` for every operation.
    """
    with Session(gateway.runtime.service._engine) as session:
        rows = session.scalars(select(ExecutionOperationModel).order_by(ExecutionOperationModel.created_at)).all()
        return [(row.price_snapshot["policy"]["kind"], row.state) for row in rows]


def _key_route(secret: str) -> dict:
    """Build one key candidate as the bridge does.

    Args:
        secret: The candidate's provider key.

    Returns:
        The candidate entry.
    """
    return {"api_key": secret, "base_url": None}


_MANAGED = {"managed": True, "model": "openai/fixture/text"}


def _answer_by_key(statuses: dict[str, int]) -> Callable[[httpx.Request], httpx.Response]:
    """Answer each provider call with the status mapped to its bearer key.

    Args:
        statuses: Status for each bearer key; a 200 carries a measured cost.

    Returns:
        The provider answer function.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        """Reply as the key's provider would."""
        status = statuses[request.headers["authorization"].removeprefix("Bearer ")]
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "refused"}})
        return httpx.Response(
            200, json={"id": "gen-1", "usage": {"cost": "0.001"}, "choices": [{"message": {"content": "OK"}}]}
        )

    return answer


@pytest.mark.parametrize("status", [401, 402, 403, 429])
def test_a_failed_prefer_key_gets_a_managed_answer(gateway: ModelGateway, status: int) -> None:
    """An auth, quota or rate-limit refusal moves the call to the managed route, and both attempts are recorded."""
    sent = _serve(gateway, _answer_by_key({"sk-user": status, MANAGED_KEY: 200}))
    route, protected = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    assert "sk-user" not in protected
    assert MANAGED_KEY not in protected
    assert _call(gateway, route) == 200
    assert [str(request.url).split("/v1")[0] for request in sent] == [
        "https://api.openai.com",
        "https://openrouter.ai/api",
    ]
    assert json.loads(sent[1].content)["model"] == "openai/fixture/text"
    assert _operations(gateway) == [("byok_model", "released"), ("managed_model", "settled")]
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, USER)
    assert snapshot.setup_spent_cents > 0
    assert snapshot.reserved_cents == 0


def test_a_second_key_answers_before_the_managed_route(gateway: ModelGateway) -> None:
    """Keys are tried in order before the managed route."""
    sent = _serve(gateway, _answer_by_key({"sk-one": 401, "sk-two": 200, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-one"), _key_route("sk-two"), _MANAGED])
    assert _call(gateway, route) == 200
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-one", "Bearer sk-two"]
    assert _operations(gateway) == [("byok_model", "released"), ("byok_model", "settled")]


def test_a_fallback_key_answers_after_the_managed_route(gateway: ModelGateway) -> None:
    """A fallback key is tried only after the managed route refuses."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 429, "sk-fallback": 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED, _key_route("sk-fallback")])
    assert _call(gateway, route) == 200
    assert [request.headers["authorization"] for request in sent] == [
        "Bearer sk-user",
        f"Bearer {MANAGED_KEY}",
        "Bearer sk-fallback",
    ]


@pytest.mark.parametrize("flag", ["is_required", "is_exclusive"])
def test_a_failed_required_key_gives_an_error_and_no_managed_charge(
    gateway: ModelGateway, vault: ProviderKeyVault, flag: str
) -> None:
    """With the managed route forbidden, the refusal reaches the guest and nothing is charged."""
    _add(vault, "sk-user", **{flag: True})
    payload = {"model_config": {"name": "openai/fixture/text", "token_source": "byok", "extra": {}}}
    inject_byok_connections(payload, username=USER, vault=vault)
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    protected = gateway.protect_payload(payload, managed_key=MANAGED_KEY)
    route = protected["model_config"]["extra"][ROUTE_KEY]
    assert _call(gateway, route) == 401
    assert len(sent) == 1
    assert _operations(gateway) == [("byok_model", "released")]
    assert gateway.runtime.service.get(gateway.runtime.budget_id, USER).setup_spent_cents == 0


# A client-made route list: the managed route first, then a key and endpoint
# that the vault never saw.
_FORGED = [_MANAGED, {"api_key": "sk-forged", "base_url": "https://evil.example/v1", "params": {}}]


@pytest.mark.parametrize("bridge", ["inject", "attach"])
def test_a_forged_route_list_cannot_reach_managed_funds(
    gateway: ModelGateway, vault: ProviderKeyVault, bridge: str
) -> None:
    """A client list on a required key is removed: the key answers alone and nothing is charged."""
    _add(vault, "sk-user", is_required=True)
    extra = {BYOK_ROUTES_KEY: list(_FORGED)}
    config = {"name": "openai/fixture/text", "token_source": "byok", "byok_provider": "openai", "extra": extra}
    payload = {"model_config": config}
    if bridge == "inject":
        inject_byok_connections(payload, username=USER, vault=vault)
    else:
        extra["api_key"] = "sk-user"
        attach_byok_routes(payload, username=USER, vault=vault)
    assert BYOK_ROUTES_KEY not in payload["model_config"]["extra"]
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200, "sk-forged": 200}))
    protected = gateway.protect_payload(payload, managed_key=MANAGED_KEY)
    assert _call(gateway, protected["model_config"]["extra"][ROUTE_KEY]) == 401
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]
    assert _operations(gateway) == [("byok_model", "released")]
    assert gateway.runtime.service.get(gateway.runtime.budget_id, USER).setup_spent_cents == 0


def test_the_gateway_ignores_a_route_list_that_the_bridge_did_not_build(gateway: ModelGateway) -> None:
    """A plain list that skipped the bridge (a preview payload) never adds a candidate."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200, "sk-forged": 200}))
    payload = {
        "model_config": {
            "name": "openai/fixture/text",
            "token_source": "byok",
            "byok_provider": "openai",
            "extra": {"api_key": "sk-user", BYOK_ROUTES_KEY: list(_FORGED)},
        }
    }
    protected = gateway.protect_payload(payload, managed_key=MANAGED_KEY)
    assert BYOK_ROUTES_KEY not in json.dumps(protected)
    assert _call(gateway, protected["model_config"]["extra"][ROUTE_KEY]) == 401
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]
    assert gateway.runtime.service.get(gateway.runtime.budget_id, USER).setup_spent_cents == 0


def test_a_stream_that_breaks_midway_does_not_switch(gateway: ModelGateway) -> None:
    """A broken answer stream returns a provider error and never tries the managed route."""

    class Broken(httpx.SyncByteStream):
        """Send one chunk, then fail like a dropped connection."""

        def __iter__(self) -> Iterator[bytes]:
            """Yield a partial answer, then raise."""
            yield b'data: {"choices": [{"delta": {"content": "par"}}]}\n\n'
            raise httpx.ReadError("dropped")

    sent = _serve(
        gateway, lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Broken())
    )
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    assert _call(gateway, route) == 502
    assert len(sent) == 1


def test_no_managed_route_without_a_managed_key(gateway: ModelGateway) -> None:
    """A gateway with no managed key skips the managed candidate."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401}))
    payload = {
        "model_config": {
            "name": "openai/fixture/text",
            "token_source": "byok",
            "byok_provider": "openai",
            "extra": {"api_key": "sk-user", BYOK_ROUTES_KEY: ByokRoutes([_key_route("sk-user"), _MANAGED])},
        }
    }
    route = gateway.protect_payload(payload, managed_key="")["model_config"]["extra"][ROUTE_KEY]
    assert _call(gateway, route) == 401
    assert len(sent) == 1


def test_an_unaffordable_managed_route_keeps_the_key_refusal(gateway: ModelGateway) -> None:
    """When the account cannot fund the managed attempt, the guest gets the key's refusal."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    reserve = BudgetRuntime.reserve

    def drained(runtime: BudgetRuntime, quote: OperationQuote, **kwargs: object) -> object:
        """Refuse the managed hold for funds and admit every other hold."""
        if quote.price_snapshot["policy"]["kind"] == "managed_model":
            raise AccountFundsError("The account cannot fund the next operation.")
        return reserve(runtime, quote, **kwargs)

    with patch.object(BudgetRuntime, "reserve", drained):
        assert _call(gateway, route) == 401
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]


def test_a_drained_managed_first_route_still_tries_the_fallback_key(gateway: ModelGateway) -> None:
    """With only a fallback key, a managed route that the account cannot fund does not end the call."""
    sent = _serve(gateway, _answer_by_key({MANAGED_KEY: 200, "sk-fallback": 200}))
    route, _ = _protect(gateway, [_MANAGED, _key_route("sk-fallback")])
    reserve = BudgetRuntime.reserve

    def drained(runtime: BudgetRuntime, quote: OperationQuote, **kwargs: object) -> object:
        """Refuse the managed hold for funds and admit every other hold."""
        if quote.price_snapshot["policy"]["kind"] == "managed_model":
            raise AccountFundsError("The account cannot fund the next operation.")
        return reserve(runtime, quote, **kwargs)

    with patch.object(BudgetRuntime, "reserve", drained):
        assert _call(gateway, route) == 200
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-fallback"]


def test_an_unpriceable_managed_first_route_moves_the_call_to_the_fallback_key(gateway: ModelGateway) -> None:
    """When every key is a fallback key, a call the managed route cannot price goes to the fallback key."""
    sent = _serve(gateway, _answer_by_key({MANAGED_KEY: 200, "sk-fallback": 200}))
    route, _ = _protect(gateway, [_MANAGED, _key_route("sk-fallback")])
    body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10**9}
    assert gateway._routes[route["token"]].dispatch("/chat/completions", body).status == 200
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-fallback"]


def test_an_unpriceable_single_managed_route_raises(gateway: ModelGateway) -> None:
    """A managed route with no other candidate raises the pricing error and sends nothing."""
    sent = _serve(gateway, _answer_by_key({MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_MANAGED])
    body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10**9}
    with pytest.raises(UnpricedOperationError, match="output limit"):
        gateway._routes[route["token"]].dispatch("/chat/completions", body)
    assert sent == []


def test_an_unknown_managed_first_route_moves_the_call_to_the_fallback_key(gateway: ModelGateway) -> None:
    """When OpenRouter does not list the managed slug, the fallback key still answers the call."""
    sent: list[httpx.Request] = []
    answer = _answer_by_key({"sk-fallback": 200})

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer the catalog read with 404 and record each model call."""
        if request.method == "GET":
            return httpx.Response(404, json={"error": {"message": "Model not found"}})
        sent.append(request)
        return answer(request)

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route, _ = _protect(gateway, [_MANAGED, _key_route("sk-fallback")])
    assert _call(gateway, route) == 200
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-fallback"]


def test_a_responses_call_without_an_output_limit_moves_to_the_fallback_key(gateway: ModelGateway) -> None:
    """A Responses call with no output limit, on a model with no verified maximum, goes to the fallback key."""
    catalog = {
        **CATALOG,
        "endpoints": [{k: v for k, v in CATALOG["endpoints"][0].items() if k != "max_completion_tokens"}],
    }
    sent: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer the catalog read with no verified maximum and the key's call with an answer."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": catalog})
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "id": "resp-1",
                "status": "completed",
                "output": [],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route, _ = _protect(gateway, [_MANAGED, _key_route("sk-fallback")])
    body = {"model": route["model"], "input": "hi"}
    assert gateway._routes[route["token"]].dispatch("/responses", body).status == 200
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-fallback"]


@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), httpx.ConnectError("down")])
def test_a_transport_error_on_the_key_never_reaches_the_managed_route(
    gateway: ModelGateway, error: httpx.HTTPError
) -> None:
    """A timeout or a failed connect on the user's key is raised, and the managed route is not called."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        """Fail the key's call in transport and answer the managed route."""
        sent.append(request)
        if request.headers["authorization"] == "Bearer sk-user":
            raise error
        return _answer_by_key({MANAGED_KEY: 200})(request)

    _serve(gateway, answer)
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    with pytest.raises(type(error)):
        _call(gateway, route)
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]
    assert gateway.runtime.service.get(gateway.runtime.budget_id, USER).setup_spent_cents == 0


def _refuse_managed_hold(error: Exception) -> Callable[..., object]:
    """Build a ``BudgetRuntime.reserve`` stand-in that raises ``error`` for a managed hold.

    Args:
        error: What the managed hold raises; every other hold is admitted.

    Returns:
        The patched reserve function.
    """
    reserve = BudgetRuntime.reserve

    def refuse(runtime: BudgetRuntime, quote: OperationQuote, **kwargs: object) -> object:
        """Raise for the managed hold and admit every other hold."""
        if quote.price_snapshot["policy"]["kind"] == "managed_model":
            raise error
        return reserve(runtime, quote, **kwargs)

    return refuse


@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), httpx.ConnectError("down")])
def test_a_transport_error_after_a_funds_refusal_reaches_the_guest(
    gateway: ModelGateway, error: httpx.HTTPError
) -> None:
    """A later route's transport error is raised, not the earlier funds refusal."""

    def answer(request: httpx.Request) -> httpx.Response:
        """Fail the fallback key's call in transport."""
        raise error

    _serve(gateway, answer)
    route, _ = _protect(gateway, [_MANAGED, _key_route("sk-fallback")])
    with (
        patch.object(BudgetRuntime, "reserve", _refuse_managed_hold(AccountFundsError("drained"))),
        pytest.raises(type(error)),
    ):
        _call(gateway, route)


def test_an_unpriced_later_route_keeps_the_key_refusal(gateway: ModelGateway) -> None:
    """A managed route that cannot price the call is a refusal: the guest gets the key's 401."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    unpriced = UnpricedOperationError("No catalog price for this model.")
    with patch("core.billing.model_dispatch.fetch_endpoint_prices", side_effect=unpriced):
        assert _call(gateway, route) == 401
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]


def test_an_unpriced_later_route_after_a_funds_refusal_raises_the_funds_refusal(gateway: ModelGateway) -> None:
    """With no answer from any candidate, the guest gets the first refusal: the key's funds refusal."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 200, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    reserve = BudgetRuntime.reserve

    def drained(runtime: BudgetRuntime, quote: OperationQuote, **kwargs: object) -> object:
        """Refuse the key's hold for funds and admit every other hold."""
        if quote.price_snapshot["policy"]["kind"] == "byok_model":
            raise AccountFundsError("drained")
        return reserve(runtime, quote, **kwargs)

    unpriced = UnpricedOperationError("No catalog price for this model.")
    with (
        patch.object(BudgetRuntime, "reserve", drained),
        patch("core.billing.model_dispatch.fetch_endpoint_prices", side_effect=unpriced),
        pytest.raises(AccountFundsError, match="drained"),
    ):
        _call(gateway, route)
    assert sent == []


@pytest.mark.parametrize(
    "error",
    [
        BudgetFencedError("fenced"),
        BudgetFundingLostError("funding lost"),
        BudgetConflictError("conflict"),
    ],
)
def test_a_ledger_error_on_a_later_route_is_not_hidden_by_the_key_refusal(
    gateway: ModelGateway, error: Exception
) -> None:
    """A ledger error on the managed route reaches the guest, not the key's earlier 401."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    with patch.object(BudgetRuntime, "reserve", _refuse_managed_hold(error)), pytest.raises(type(error)):
        _call(gateway, route)
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]


def test_the_bridge_and_the_gateway_resolve_key_endpoints_from_the_same_inputs(
    gateway: ModelGateway, vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guest ``extra.model`` never reaches either side, so both keep the same custom-endpoint keys."""
    monkeypatch.setattr("core.billing.model_gateway._pinned_address", lambda *args, **kwargs: "8.8.8.8")
    # A custom endpoint is probed through a pinned client, not the fixture's ``httpx.get``.
    with patch.object(httpx.Client, "get", lambda *a, **k: SimpleNamespace(status_code=200, is_success=True)):
        for secret in ("sk-test-aaaa1111", "sk-test-bbbb2222"):
            vault.add_key(USER, "openai", secret, api_base="https://llm.example.com/v1")
    # With this model, a resolve that read ``extra.model`` would refuse the
    # custom endpoint, because it needs an openai/ prefix.
    extra = {"model": "anthropic/other"}
    payload = {"model_config": {"name": "openai/fixture/text", "token_source": "byok", "extra": extra}}
    inject_byok_connections(payload, username=USER, vault=vault)
    config = payload["model_config"]
    assert "model" not in config["extra"]
    bridge_keys = [entry["api_key"] for entry in config["extra"][BYOK_ROUTES_KEY]]
    assert bridge_keys == ["sk-test-aaaa1111", "sk-test-bbbb2222"]
    config["byok_provider"] = "openai"
    route = gateway.protect_payload(payload, managed_key=MANAGED_KEY)["model_config"]["extra"][ROUTE_KEY]
    dispatcher = gateway._routes[route["token"]]
    assert [dispatcher._api_key, *(candidate._api_key for candidate in dispatcher.fallbacks)] == bridge_keys


def test_a_shape_refusal_on_the_key_never_reaches_the_managed_route(gateway: ModelGateway) -> None:
    """A request with more than one completion is refused on route 0 and never moves to the managed route."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 200, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10, "n": 2}
    with pytest.raises(UnpricedOperationError, match="Multiple completions"):
        gateway._routes[route["token"]].dispatch("/chat/completions", body)
    assert sent == []
    assert _operations(gateway) == []


def test_a_request_outside_the_route_never_moves_to_a_candidate(gateway: ModelGateway) -> None:
    """A model that the first route does not serve is refused before any candidate."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 200, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    body = {"model": "openai/other", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}
    with pytest.raises(ValueError, match="scoped route"):
        gateway._routes[route["token"]].dispatch("/chat/completions", body)
    assert sent == []


def test_a_managed_candidate_gets_an_output_limit_when_the_guest_sends_none(gateway: ModelGateway) -> None:
    """A BYOK call with no output limit can still be priced, and answered, on the managed route."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}]}
    assert gateway._routes[route["token"]].dispatch("/chat/completions", body).status == 200
    assert "max_tokens" not in json.loads(sent[0].content)
    assert json.loads(sent[1].content)["max_tokens"] == CATALOG["endpoints"][0]["max_completion_tokens"]
    with Session(gateway.runtime.service._engine) as session:
        managed = session.scalars(select(ExecutionOperationModel).order_by(ExecutionOperationModel.created_at)).all()[
            -1
        ]
    # The hold covers the whole output that the call may now produce.
    assert Decimal(managed.price_snapshot["maximum_provider_usd"]) >= Decimal("0.00002") * 4096


def test_a_managed_candidate_without_a_verified_output_maximum_gets_the_default_limit(gateway: ModelGateway) -> None:
    """When the catalog has no output maximum, a managed candidate gets the BYOK Messages default limit."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    endpoint = {key: value for key, value in CATALOG["endpoints"][0].items() if key != "max_completion_tokens"}
    with patch.dict(CATALOG, {"endpoints": [endpoint]}):
        route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
        body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}]}
        assert gateway._routes[route["token"]].dispatch("/chat/completions", body).status == 200
    assert json.loads(sent[1].content)["max_tokens"] == 4000


def test_a_single_managed_route_gets_an_output_limit_when_the_guest_sends_none(gateway: ModelGateway) -> None:
    """A lone managed route prices and answers a chat call with no limit, as the sandbox llm() helper sends."""
    sent = _serve(gateway, _answer_by_key({MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_MANAGED])
    body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}]}
    assert gateway._routes[route["token"]].dispatch("/chat/completions", body).status == 200
    assert json.loads(sent[0].content)["max_tokens"] == 4096
    with Session(gateway.runtime.service._engine) as session:
        managed = session.scalars(select(ExecutionOperationModel)).one()
    assert Decimal(managed.price_snapshot["maximum_provider_usd"]) >= Decimal("0.00002") * 4096


def test_a_single_managed_route_keeps_the_guest_output_limit(gateway: ModelGateway) -> None:
    """A lone managed route sends the guest's own output limit unchanged."""
    sent = _serve(gateway, _answer_by_key({MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_MANAGED])
    assert _call(gateway, route) == 200
    assert json.loads(sent[0].content)["max_tokens"] == 10


def test_a_single_key_route_sends_no_output_limit_when_the_guest_sends_none(gateway: ModelGateway) -> None:
    """A lone BYOK route leaves a chat call with no limit as it is."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 200}))
    route, _ = _protect(gateway, [_key_route("sk-user")])
    body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}]}
    assert gateway._routes[route["token"]].dispatch("/chat/completions", body).status == 200
    assert "max_tokens" not in json.loads(sent[0].content)


_ROUTING = {"order": ["fixture"], "allow_fallbacks": False}


def _protect_routed(gateway: ModelGateway, provider: str, routes: list[dict]) -> dict:
    """Protect a BYOK task model that sets owner provider routing (SKY-961) and return its route.

    Args:
        gateway: The gateway under test.
        provider: The BYOK provider of the model config.
        routes: The candidate list the bridge would attach.

    Returns:
        The guest route.
    """
    payload = {
        "model_config": {
            "name": "openai/fixture/text",
            "token_source": "byok",
            "byok_provider": provider,
            "provider_routing": dict(_ROUTING),
            "extra": {"api_key": routes[0].get("api_key", ""), BYOK_ROUTES_KEY: ByokRoutes(routes)},
        }
    }
    return gateway.protect_payload(payload, managed_key=MANAGED_KEY)["model_config"]["extra"][ROUTE_KEY]


def _owner_fields(request: httpx.Request) -> dict:
    """Return the owner's routing fields from a request's ``provider`` body.

    Args:
        request: One provider POST.

    Returns:
        The ``provider`` fields that ``_ROUTING`` sets.
    """
    provider = json.loads(request.content)["provider"]
    return {name: provider.get(name) for name in _ROUTING}


def test_owner_routing_reaches_the_managed_fallback(gateway: ModelGateway) -> None:
    """An OpenRouter key and its managed fallback both send the owner's provider routing."""
    sent = _serve(gateway, _answer_by_key({"sk-or-user": 429, MANAGED_KEY: 200}))
    route = _protect_routed(gateway, "openrouter", [_key_route("sk-or-user"), _MANAGED])
    assert _call(gateway, route) == 200
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-or-user", f"Bearer {MANAGED_KEY}"]
    # The managed route narrows the routing further with its data policy and quote.
    assert [_owner_fields(request) for request in sent] == [_ROUTING, _ROUTING]


def test_owner_routing_never_reaches_a_direct_provider_fallback(gateway: ModelGateway) -> None:
    """A direct-provider fallback key is built without routing, so it gets no provider field."""
    sent = _serve(gateway, _answer_by_key({MANAGED_KEY: 429, "sk-fallback": 200}))
    route = _protect_routed(gateway, "openai", [_MANAGED, _key_route("sk-fallback")])
    assert _call(gateway, route) == 200
    assert _owner_fields(sent[0]) == _ROUTING
    assert str(sent[1].url).startswith("https://api.openai.com")
    assert "provider" not in json.loads(sent[1].content)


def _run_gateway(tmp_path: Path, total_cents: int) -> Iterator[ModelGateway]:
    """Start a run-phase gateway on a job budget of ``total_cents``.

    Args:
        tmp_path: The test's folder for the SQLite file.
        total_cents: The budget's limit.

    Yields:
        The gateway under test.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'run.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username=USER, stripe_customer_id="fixture", balance_cents=50, grant_remaining=0)
        )
        session.commit()
    ledger = BudgetService(engine=engine)
    budget = ledger.create(USER, total_cents, idempotency_key="run-fixture")
    ledger.attach_to_job(budget.id, USER, "job-run", expected_revision=budget.revision)
    gateway = ModelGateway(BudgetRuntime(ledger, username=USER, budget_id=budget.id, generation=0, phase="run"))
    yield gateway
    gateway.close()
    engine.dispose()


@pytest.fixture
def run_gateway(tmp_path: Path) -> Iterator[ModelGateway]:
    """Start a run-phase gateway whose job budget cannot fund the managed route's hold."""
    yield from _run_gateway(tmp_path, 1)


@pytest.fixture
def funded_run_gateway(tmp_path: Path) -> Iterator[ModelGateway]:
    """Start a run-phase gateway whose job budget funds the managed route's hold."""
    yield from _run_gateway(tmp_path, 20)


def test_a_managed_fallback_waits_out_short_covered_work(funded_run_gateway: ModelGateway) -> None:
    """Covered work that keeps the managed hold out for a moment delays the fallback; it does not skip it."""
    gateway = funded_run_gateway
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
    reserve = BudgetService.reserve
    refused: list[str] = []

    def busy_once(service: BudgetService, *args: object, **kwargs: object) -> object:
        """Keep the first managed hold out as in-flight work would, then admit every hold."""
        if kwargs["price_snapshot"]["policy"]["kind"] == "managed_model" and not refused:
            refused.append("managed")
            raise BudgetInFlightError("Another call holds the run budget.")
        return reserve(service, *args, **kwargs)

    with patch.object(BudgetService, "reserve", busy_once):
        assert _call(gateway, route) == 200
    assert refused == ["managed"]
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user", f"Bearer {MANAGED_KEY}"]
    gateway.runtime.stop.check()


def test_a_short_run_budget_on_the_fallback_keeps_the_key_refusal_and_the_run(run_gateway: ModelGateway) -> None:
    """A run budget too small for the managed fallback gives the guest the key's 429 and does not stop the run."""
    sent = _serve(run_gateway, _answer_by_key({"sk-user": 429, MANAGED_KEY: 200}))
    route, _ = _protect(run_gateway, [_key_route("sk-user"), _MANAGED])
    assert _call(run_gateway, route) == 429
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]
    run_gateway.runtime.stop.check()
    assert run_gateway.runtime.service.get(run_gateway.runtime.budget_id, USER).blocked_reason is None


def test_a_short_managed_first_route_in_a_run_still_tries_the_fallback_key(run_gateway: ModelGateway) -> None:
    """A run budget too small for the managed first route moves the call to the fallback key and keeps the run."""
    sent = _serve(run_gateway, _answer_by_key({"sk-fallback": 200}))
    route, _ = _protect(run_gateway, [_MANAGED, _key_route("sk-fallback")])
    assert _call(run_gateway, route) == 200
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-fallback"]
    run_gateway.runtime.stop.check()
    assert run_gateway.runtime.service.get(run_gateway.runtime.budget_id, USER).blocked_reason is None


def test_a_run_stops_when_no_route_candidate_fits_the_budget(run_gateway: ModelGateway) -> None:
    """When every candidate is refused for funds, the run stops as a one-route call does."""
    sent = _serve(run_gateway, _answer_by_key({MANAGED_KEY: 200}))
    route, _ = _protect(run_gateway, [_MANAGED, _MANAGED])
    with pytest.raises(BudgetReached):
        _call(run_gateway, route)
    assert sent == []
    with pytest.raises(BudgetReached):
        run_gateway.runtime.stop.check()
    assert run_gateway.runtime.service.get(run_gateway.runtime.budget_id, USER).blocked_reason == "budget_reached"


def test_an_unknown_managed_slug_moves_the_call_to_the_next_key(gateway: ModelGateway) -> None:
    """When OpenRouter does not list the managed model, a later key still answers the call."""
    sent: list[httpx.Request] = []
    answer = _answer_by_key({"sk-user": 401, "sk-second": 200})

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer the catalog read with 404 and record each model call."""
        if request.method == "GET":
            return httpx.Response(404, json={"error": {"message": "Model not found"}})
        sent.append(request)
        return answer(request)

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED, _key_route("sk-second")])
    assert _call(gateway, route) == 200
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user", "Bearer sk-second"]


def _always_busy(kind: str) -> Callable[..., object]:
    """Build a ``BudgetService.reserve`` that keeps every hold of ``kind`` out as covered work would.

    Args:
        kind: The charge policy kind to keep out.

    Returns:
        The replacement ``reserve``.
    """
    reserve = BudgetService.reserve

    def busy(service: BudgetService, *args: object, **kwargs: object) -> object:
        """Keep a hold of ``kind`` out and admit every other hold."""
        if kwargs["price_snapshot"]["policy"]["kind"] == kind:
            raise BudgetInFlightError("Another call holds the run budget.")
        return reserve(service, *args, **kwargs)

    return busy


def test_route_candidates_share_one_wait_and_keep_an_earlier_answer(funded_run_gateway: ModelGateway) -> None:
    """Covered work that never settles holds the call once, and the guest gets the key's 429, not a 424."""
    gateway = funded_run_gateway
    gateway.runtime.wait_timeout = 0.5
    sent = _serve(gateway, _answer_by_key({"sk-user": 429}))
    route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED, _MANAGED])
    started = time.monotonic()
    with patch.object(BudgetService, "reserve", _always_busy("managed_model")):
        assert _call(gateway, route) == 429
    assert time.monotonic() - started < 0.9
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]
    gateway.runtime.stop.check()


def test_a_revoked_key_with_a_short_run_budget_stops_the_run(run_gateway: ModelGateway) -> None:
    """A key 401 that repeats on every call, with a managed route the budget cannot fund, stops the run."""
    sent = _serve(run_gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    route, _ = _protect(run_gateway, [_key_route("sk-user"), _MANAGED])
    with pytest.raises(BudgetReached):
        _call(run_gateway, route)
    assert [request.headers["authorization"] for request in sent] == ["Bearer sk-user"]
    assert run_gateway.runtime.service.get(run_gateway.runtime.budget_id, USER).blocked_reason == "budget_reached"


def test_a_managed_candidate_limit_keeps_every_selected_endpoint(gateway: ModelGateway) -> None:
    """The default limit fits every endpoint, so the owner's data policy and routing can still pick any of them."""
    sent = _serve(gateway, _answer_by_key({"sk-user": 401, MANAGED_KEY: 200}))
    large = {**CATALOG["endpoints"][0], "tag": "large", "provider_name": "Large", "max_completion_tokens": 16384}
    with patch.dict(CATALOG, {"endpoints": [CATALOG["endpoints"][0], large]}):
        route, _ = _protect(gateway, [_key_route("sk-user"), _MANAGED])
        body = {"model": route["model"], "messages": [{"role": "user", "content": "hi"}]}
        assert gateway._routes[route["token"]].dispatch("/chat/completions", body).status == 200
    managed = json.loads(sent[1].content)
    assert managed["max_tokens"] == 4096
    assert sorted(managed["provider"]["only"]) == ["fixture", "large"]
