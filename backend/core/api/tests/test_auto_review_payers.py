"""Test the auto-review on each route a chat turn can take: who pays, and what a failure does (SKY-1405).

The four routes are web managed, web BYOK, Mac managed and Mac BYOK. A BYOK
turn has two review models: the decision model on an OpenRouter key, and the
turn's own model on any other key. Each test runs the production sender, the
production reviewer and the production gate; only the provider is synthetic.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from ...billing.budgets import BudgetError
from ...billing.tests.test_decision_dispatch import CATALOG
from ...config import settings
from ...constants import TOKEN_SOURCE_BYOK
from ...local.managed_models import HOSTED_INFERENCE_KEY
from ...models import ModelConfig
from ...service_gateway.agents import auto_review as review_mod
from ...service_gateway.agents import generalist as generalist_module
from ...service_gateway.agents.auto_review import AutoReviewer
from ...service_gateway.agents.generalist import ApprovalRegistry, WizardState, _TurnAuthoringFlag, approval_key
from ...storage.models import Base, BillingCustomerModel, ExecutionOperationModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import generalist_agent as agent_mod
from ..routers import managed_inference
from .test_generalist_approval_choices import _decision, _pending, _wrap

_PLATFORM_KEY = "synthetic-platform-key"
_USER_KEY = "synthetic-user-key"
_CLAUDE = "openrouter/anthropic/claude-sonnet-4.5"
_MANAGED_ROUTES = ("web-managed", "mac-managed")
_OPENROUTER_KEY_ROUTES = ("web-byok", "mac-byok")
_OTHER_KEY_ROUTES = ("web-byok-other", "mac-byok-other")
_ROUTES = (*_MANAGED_ROUTES, *_OPENROUTER_KEY_ROUTES, *_OTHER_KEY_ROUTES)
_TOOL = "rename_job_optimizations"
_SECRET = "sk-or-v1-" + "a" * 48


def _config(route: str) -> ModelConfig:
    """Return the resolved model config of a turn on one route.

    Args:
        route: The route name.

    Returns:
        The config, as the model resolver builds it.
    """
    if route == "web-managed":
        return ModelConfig(name=_CLAUDE)
    if route == "mac-managed":
        return ModelConfig(name=_CLAUDE, extra={HOSTED_INFERENCE_KEY: True})
    provider = "openrouter" if route in _OPENROUTER_KEY_ROUTES else "anthropic"
    return ModelConfig(
        name=_CLAUDE if provider == "openrouter" else "anthropic/claude-sonnet-4.5",
        token_source=TOKEN_SOURCE_BYOK,
        byok_provider=provider,
        extra={"api_key": _USER_KEY},
    )


class _World:
    """A wallet, a synthetic provider, a hosted server and the user's own model."""

    def __init__(self, engine: Any) -> None:
        """Start with an allowing provider.

        Args:
            engine: The database with the wallet of ``alice``.
        """
        self.engine = engine
        self.status = 200
        self.choice: Any = "allow"
        self.confidence: Any = 0.9
        self.linked = True
        self.hosted_status: int | None = None
        self.posts: list[httpx.Request] = []
        self.chats: list[list[dict[str, Any]]] = []

    def provider(self, request: httpx.Request) -> httpx.Response:
        """Answer OpenRouter's price lookup and decision call.

        Args:
            request: The outgoing request.

        Returns:
            The prices, or the decision answer.
        """
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        self.posts.append(request)
        # An error status keeps a readable verdict, so only the status can refuse it.
        return httpx.Response(
            self.status, content=_decision(self.choice, self.confidence), headers={"content-type": "application/json"}
        )

    def chat(self, *, messages: list[dict[str, Any]]) -> list[str]:
        """Answer as the user's own model.

        Args:
            messages: The review question.

        Returns:
            The model's text.

        Raises:
            RuntimeError: When the test asks for a provider error.
        """
        self.chats.append(messages)
        if self.status >= 400:
            raise RuntimeError("provider failed")
        return [json.dumps({"verdict": self.choice, "confidence": self.confidence})]

    def sent(self) -> str:
        """Return all text that went to a review model."""
        return "".join(p.content.decode() for p in self.posts) + json.dumps(self.chats)

    def set_balance(self, cents: int) -> None:
        """Change the wallet's balance.

        Args:
            cents: The new balance.
        """
        with Session(self.engine) as session:
            session.scalars(select(BillingCustomerModel)).one().balance_cents = cents
            session.commit()

    def operations(self) -> list[tuple[str, int]]:
        """Return the state and the charge of each wallet operation."""
        with Session(self.engine) as session:
            return [(o.state, o.actual_wallet_units) for o in session.scalars(select(ExecutionOperationModel))]


@pytest.fixture
def world(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> _World:
    """Run the real senders, gate, ledger and hosted route over synthetic providers.

    Args:
        tmp_path: Private database directory.
        monkeypatch: Replaces the provider network, the hosted connection and the user's model.

    Returns:
        The world, with 100 cents for ``alice``.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'review.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=100, grant_remaining=0)
        )
        session.commit()
    made = _World(engine)
    monkeypatch.setattr(settings, "usage_markup", 1.0)
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr(_PLATFORM_KEY))
    monkeypatch.setattr(review_mod, "data_policy_for", lambda username: "deny")
    client_factory = httpx.Client
    monkeypatch.setattr(
        review_mod,
        "httpx",
        SimpleNamespace(Client=lambda **kwargs: client_factory(transport=httpx.MockTransport(made.provider), **kwargs)),
    )
    monkeypatch.setattr(agent_mod, "build_byok_review_lm", lambda config, timeout: made.chat)

    app = FastAPI()
    app.include_router(managed_inference.create_managed_inference_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("alice", "user", (), desktop=True)
    hosted = TestClient(app)
    hosted_settings = SimpleNamespace(local_mode=False, openrouter_api_key=SecretStr(_PLATFORM_KEY))
    monkeypatch.setattr(managed_inference, "settings", hosted_settings)

    def forward(
        _engine: Any, _username: str, method: str, path: str, _query: str, headers: dict[str, str], body: bytes
    ) -> Any:
        """Carry a call of the Mac app to the hosted router, as the linked account.

        Args:
            _engine: The local database.
            _username: The local user.
            method: The HTTP verb.
            path: The hosted path.
            _query: The query string.
            headers: The request headers.
            body: The request body.

        Returns:
            The open answer.

        Raises:
            RuntimeError: When no account is linked.
        """
        assert _PLATFORM_KEY not in f"{headers}{body!r}"
        if not made.linked:
            raise RuntimeError("no linked account")
        reply = hosted.request(method, f"/{path}", headers=headers, content=body)
        return SimpleNamespace(
            status=made.hosted_status or reply.status_code, chunks=lambda: iter([reply.content]), close=lambda: None
        )

    monkeypatch.setattr(review_mod.hosted_proxy, "forward", forward)
    return made


async def _turn_reviewer(
    world: _World, monkeypatch: pytest.MonkeyPatch, route: str, message: str = "Rename my run"
) -> AutoReviewer | None:
    """Return the reviewer that a real Auto turn on ``route`` builds.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind and replaces the agent loop.
        route: The route name.
        message: The user's message.

    Returns:
        The turn's reviewer.
    """
    seen: list[AutoReviewer | None] = []

    async def fake_drive(**kwargs: Any) -> str:
        """Record the turn's reviewer.

        Args:
            **kwargs: The turn's arguments.

        Returns:
            A fixed reply.
        """
        seen.append(kwargs.get("auto_review"))
        return "ok"

    config = _config(route)
    monkeypatch.setattr(settings, "local_mode", route.startswith("mac"))
    monkeypatch.setattr(generalist_module, "_drive_generalist_agent", fake_drive)
    monkeypatch.setattr(generalist_module, "build_turn_lm", lambda _config: object())
    async for _event in generalist_module.run_generalist_agent(
        wizard_state=WizardState(),
        chat_history=[],
        user_message=message,
        locale="en",
        trust_mode="auto",  # type: ignore[arg-type]
        model_config=config,
        auto_review_send=agent_mod._auto_review_sender(config, "alice", world.engine),
        command_variables=True,
    ):
        pass
    assert len(seen) == 1
    return seen[0]


async def _call(
    reviewer: AutoReviewer | None, tool: str = _TOOL, arguments: dict[str, Any] | None = None, approve: bool = False
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Make one gated call in Auto and answer its prompt when it has one.

    Args:
        reviewer: The turn's reviewer.
        tool: The tool name.
        arguments: The call's arguments.
        approve: The user's answer.

    Returns:
        The prompt's data or ``None`` when the call ran with no prompt, and the calls that ran.
    """
    events: list[dict[str, Any]] = []
    ran: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    flag.auto_review = reviewer
    wrapped = _wrap(tool, events, registry, flag, trust_mode="auto", calls=ran)
    call = asyncio.create_task(cast(Any, wrapped.func)._async_body(**(arguments or {})))
    asked = asyncio.create_task(_pending(events))
    await asyncio.wait({call, asked}, return_when=asyncio.FIRST_COMPLETED)
    if not asked.done():
        asked.cancel()
        await call
        return None, ran
    pending = await asked
    assert ran == []
    registry.resolve(approval_key(pending["id"], "alice"), approve)
    await call
    return pending, ran


@pytest.mark.parametrize("route", _ROUTES)
async def test_an_allow_runs_the_call_and_the_payer_of_the_turn_pays(
    world: _World, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """Every route reviews the call; a managed review charges the wallet and a BYOK review uses the user's key.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
        route: The route name.
    """
    prompt, ran = await _call(await _turn_reviewer(world, monkeypatch, route), arguments={"name": "Q3"})
    assert prompt is None
    assert ran == [{"name": "Q3"}]
    keys = [post.headers["authorization"] for post in world.posts]
    if route in _MANAGED_ROUTES:
        assert keys == [f"Bearer {_PLATFORM_KEY}"]
        [(state, charged)] = world.operations()
        assert state == "settled"
        assert charged > 0
        return
    assert world.operations() == []
    assert keys == ([f"Bearer {_USER_KEY}"] if route in _OPENROUTER_KEY_ROUTES else [])
    assert len(world.chats) == (0 if route in _OPENROUTER_KEY_ROUTES else 1)


@pytest.mark.parametrize("route", _ROUTES)
async def test_a_deny_stops_the_call_until_the_user_approves_anyway(
    world: _World, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """Every route shows the denial, and the user can still approve the call.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
        route: The route name.
    """
    world.choice = "deny"
    prompt, ran = await _call(await _turn_reviewer(world, monkeypatch, route), approve=True)
    assert prompt is not None
    assert prompt["auto_review"] == {"denied": True}
    assert len(ran) == 1


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize(
    "failure",
    [
        {"status": 500},
        {"status": 401},
        {"choice": "maybe"},
        {"confidence": 0.49},
        {"confidence": None},
        {"confidence": "high"},
        {"confidence": 90},
    ],
    ids=["error", "refused-key", "unknown-answer", "low", "no-confidence", "text-confidence", "out-of-range"],
)
async def test_a_review_without_a_clear_answer_asks_the_user(
    world: _World, monkeypatch: pytest.MonkeyPatch, route: str, failure: dict[str, Any]
) -> None:
    """On every route a failed or unsure review gives the normal prompt and never runs the call.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
        route: The route name.
        failure: What the review model does.
    """
    vars(world).update(failure)
    prompt, ran = await _call(await _turn_reviewer(world, monkeypatch, route))
    assert prompt is not None
    assert "auto_review" not in prompt
    assert ran == []


@pytest.mark.parametrize("route", _MANAGED_ROUTES)
async def test_an_empty_wallet_asks_the_user_and_reaches_no_provider(
    world: _World, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """Skynet does not pay for a review that the wallet cannot fund.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
        route: The route name.
    """
    world.set_balance(0)
    prompt, ran = await _call(await _turn_reviewer(world, monkeypatch, route))
    assert prompt is not None
    assert "auto_review" not in prompt
    assert ran == []
    assert world.posts == []


@pytest.mark.parametrize("route", _MANAGED_ROUTES)
async def test_a_wallet_that_empties_during_the_turn_asks_from_then_on(
    world: _World, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """The first call gets its review; after the budget ends the same turn asks the user.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
        route: The route name.
    """
    reviewer = await _turn_reviewer(world, monkeypatch, route)
    assert (await _call(reviewer))[0] is None
    world.set_balance(0)
    prompt, ran = await _call(reviewer)
    assert prompt is not None
    assert ran == []
    assert len(world.posts) == 1


async def test_a_key_that_is_used_up_during_the_turn_asks_from_then_on(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key with no credit left cannot review, so the same turn asks the user and charges no wallet.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
    """
    reviewer = await _turn_reviewer(world, monkeypatch, "web-byok")
    assert (await _call(reviewer))[0] is None
    world.status = 402
    prompt, ran = await _call(reviewer)
    assert prompt is not None
    assert ran == []
    assert world.operations() == []


async def test_a_mac_with_no_linked_account_asks_the_user(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A managed Mac turn with no link has no payer, so the normal prompt shows and nothing is charged.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
    """
    world.linked = False
    prompt, ran = await _call(await _turn_reviewer(world, monkeypatch, "mac-managed"))
    assert prompt is not None
    assert ran == []
    assert world.posts == []


async def test_a_hosted_error_with_a_readable_verdict_asks_the_user(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Mac trusts no verdict from a hosted answer with an error status.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
    """
    world.hosted_status = 502
    prompt, ran = await _call(await _turn_reviewer(world, monkeypatch, "mac-managed"))
    assert prompt is not None
    assert "auto_review" not in prompt
    assert ran == []


async def test_a_key_with_no_usable_review_model_asks_the_user(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that cannot be built for a review ends in the prompt, not in an error of the turn.

    Args:
        world: The synthetic world.
        monkeypatch: Makes the build fail.
    """

    def refuse(_config: ModelConfig, _timeout: float) -> Any:
        """Refuse to build the model.

        Args:
            _config: The turn's config.
            _timeout: The call's timeout.

        Raises:
            ValueError: Always.
        """
        raise ValueError("unsupported endpoint")

    monkeypatch.setattr(agent_mod, "build_byok_review_lm", refuse)
    prompt, ran = await _call(await _turn_reviewer(world, monkeypatch, "web-byok-other"))
    assert prompt is not None
    assert ran == []


async def test_a_server_with_no_platform_key_asks_the_user(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A managed turn whose server cannot send a review asks for the call instead of running it unchecked.

    Args:
        world: The synthetic world.
        monkeypatch: Removes the platform key.
    """
    monkeypatch.setattr(settings, "openrouter_api_key", None)
    prompt, ran = await _call(await _turn_reviewer(world, monkeypatch, "web-managed"))
    assert prompt is not None
    assert ran == []


@pytest.mark.parametrize("route", _ROUTES)
async def test_no_secret_reaches_the_review_model(world: _World, monkeypatch: pytest.MonkeyPatch, route: str) -> None:
    """The arguments and the user's message are masked before they leave on every route.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
        route: The route name.
    """
    # The clip keeps the last 2000 characters, so an unmasked key that crosses the edge would leave its tail.
    for message in (f"use {_SECRET} here", _SECRET + " " + "x" * 1980):
        reviewer = await _turn_reviewer(world, monkeypatch, route, message)
        await _call(reviewer, arguments={"api_key": "plain-value-123", "notes": f"use {_SECRET}", "name": "Q3"})
    sent = world.sent()
    assert "Q3" in sent
    assert "plain-value-123" not in sent
    assert "a" * 12 not in sent
    assert _USER_KEY not in sent
    assert _PLATFORM_KEY not in sent


@pytest.mark.parametrize("route", _ROUTES)
async def test_a_secret_change_keeps_its_prompt_outside_managed_web(
    world: _World, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """Only the managed web turn reviews a saved secret's change, as before; every other route asks the user.

    Args:
        world: The synthetic world.
        monkeypatch: Sets the host kind.
        route: The route name.
    """
    tool = min(generalist_module._ASK_WITHOUT_REVIEW_TOOLS)
    prompt, _ = await _call(await _turn_reviewer(world, monkeypatch, route), tool=tool)
    assert (prompt is None) is (route == "web-managed")
    assert bool(world.posts or world.chats) is (route == "web-managed")


@pytest.mark.parametrize("fence", ["{}", "```json\n{}\n```", "```\n{}\n```"])
def test_the_chat_review_reads_one_json_object(fence: str) -> None:
    """A model may wrap its one object in a code fence.

    Args:
        fence: The text around the object.
    """
    text = fence.replace("{}", '{"verdict": "allow", "confidence": 0.8}')
    body = review_mod.review_request("rename", {}, "x")
    assert body is not None
    verdict = review_mod.parse_decision(review_mod.send_chat_review(lambda messages: [{"text": text}], body))
    assert verdict.allowed is True


@pytest.mark.parametrize("text", ["", "allow", "[]", 'Sure: {"verdict": "allow", "confidence": 1}', "{}"])
def test_the_chat_review_refuses_any_other_answer(text: str) -> None:
    """Free text is no verdict, also when it says allow.

    Args:
        text: The model's answer.
    """
    body = review_mod.review_request("rename", {}, "x")
    assert body is not None
    with pytest.raises(review_mod.ClassificationError):
        review_mod.parse_decision(review_mod.send_chat_review(lambda messages: [text], body))


def test_the_hosted_review_route_needs_an_account_the_review_model_and_funds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route refuses a signed-out caller, any other model, and a wallet that cannot pay.

    Args:
        monkeypatch: Replaces the server settings and the paid call.
    """
    paid: list[str] = []

    def no_funds(_engine: Any, username: str, _key: str, _body: dict[str, Any]) -> bytes:
        """Refuse the reservation.

        Args:
            _engine: The wallet database.
            username: The payer.
            _key: The platform key.
            _body: The request.

        Raises:
            BudgetError: Always.
        """
        paid.append(username)
        raise BudgetError("insufficient_credits", "The wallet is empty.")

    monkeypatch.setattr(managed_inference, "send_protected_review", no_funds)
    server = SimpleNamespace(local_mode=False, openrouter_api_key=SecretStr(_PLATFORM_KEY))
    monkeypatch.setattr(managed_inference, "settings", server)
    app = FastAPI()
    app.include_router(managed_inference.create_managed_inference_router(job_store=SimpleNamespace(engine=object())))
    client = TestClient(app)
    path = f"/{review_mod.HOSTED_REVIEW_PATH}"
    body = {"model": "typesafe/jev-1.14", "username": "not-the-payer"}
    assert client.post(path, json=body).status_code == 401
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("alice", "user", (), desktop=True)
    assert client.post(path, json={**body, "model": "anthropic/claude-sonnet-4.5"}).status_code == 422
    assert paid == []
    assert client.post(path, json=body).status_code >= 400
    assert paid == ["alice"]
    server.local_mode = True
    assert client.post(path, json=body).status_code == 503
