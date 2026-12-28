"""A hosted chat turn on the sender's own saved provider key (SKY-1708).

The providers, DNS, the sandbox and the agent's tool loop are fakes. The rest is
the real path: the chat routes, the encrypted vault, the model clients with
LiteLLM, the wallet and its holds, the stored chat and the turn event log. Every
key is fake, and a provider that the test does not know raises an error.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from ...billing.byok_vault import STATUS_INVALID, STATUS_UNVERIFIED, STATUS_VERIFIED, ProviderKeyVault
from ...billing.credential_safety import REDACTED_CREDENTIAL
from ...config import settings
from ...constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ...models import ModelConfig
from ...service_gateway import language_models
from ...service_gateway.agents import attachment_sandbox, auto_review, generalist, subagents
from ...service_gateway.agents.chat_stop import allow_detached_turns
from ...service_gateway.agents.subagents import SubagentCatalog, SubagentPickError
from ...service_gateway.tests.chat_shell_box import ShellBox, chat_database, fund, open_holds, wallet_charges
from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    BillingCustomerModel,
    BillingProviderKeyModel,
    ChatMediaModel,
    ChatShareGrantModel,
)
from .. import model_catalog, model_router
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_catalog import CatalogModel, ModelCatalogResponse
from ..routers import billing as billing_mod
from ..routers import generalist_agent as agent_mod
from ..routers import late_subagents, turn_events
from ..routers.agent_history import create_agent_history_router
from ..routers.turn_events import MemoryTurnLogs, create_turn_events_router

_TURN = "/optimizations/generalist-agent"
# No digit runs that a log can hold by chance.
_KEY = "sk-MARKER-alice-own-key-Zq7Xv"
_OTHER_KEY = "sk-MARKER-bob-own-key-Wk3Yt"
_PLATFORM_KEY = "sk-platform-key-must-stay"
_ENDPOINT = "https://models.example.com/v1"
_PICK = "openai::openai/gpt-4o"
_CUSTOM_PICK = "home::openai/local-model"
_PUBLIC = "93.184.216.34"

# The conftest of these tests turns the title off, so the fixture puts the real one back.
_REAL_AI_TITLE = agent_mod._ai_title

Turn = Callable[..., Awaitable[str]]


def _completion(text: str) -> httpx.Response:
    """Build a chat completion with a usage block.

    Args:
        text: The reply.

    Returns:
        The response.
    """
    return httpx.Response(
        200,
        json={
            "id": "gen-1",
            "object": "chat.completion",
            "created": 1,
            "model": "served",
            # LiteLLM's Groq client reads it.
            "service_tier": "default",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 1000, "total_tokens": 2000, "cost": 5.0},
        },
    )


class _World:
    """A hosted server with fake providers, a fake DNS and a fake sandbox."""

    def __init__(self, engine: Engine) -> None:
        """Start with an empty wallet and a provider that answers every call.

        Args:
            engine: The database.
        """
        self.engine = engine
        self.requests: list[httpx.Request] = []
        self.addresses: dict[str, str] = {}
        self.answer: Callable[[httpx.Request], httpx.Response] = lambda _request: _completion("pong")
        self.turn: Turn = self.one_call
        self.agent: dict[str, Any] = {}
        self.boxes: list[ShellBox] = []
        self.box_options: list[Any] = []
        self.user = "alice"
        app = FastAPI()

        @app.exception_handler(DomainError)
        async def _domain_error(_request: Request, exc: DomainError) -> JSONResponse:
            """Render a domain error with its code, as the app does."""
            return JSONResponse(
                status_code=exc.status_code, content={"code": exc.code, "params": exc.params, "detail": exc.detail}
            )

        store = SimpleNamespace(engine=engine)
        app.state.job_store = store
        app.include_router(agent_mod.create_generalist_agent_router(job_store=store))
        app.include_router(create_turn_events_router(job_store=store))
        app.include_router(create_agent_history_router(job_store=store))
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(self.user, "user", ())
        self.client = TestClient(app)

    async def one_call(self, **agent: Any) -> str:
        """Answer the turn with one model call.

        Args:
            **agent: The arguments of the agent's tool loop.

        Returns:
            The reply.
        """
        return (await agent["lm"].acall(messages=[{"role": "user", "content": "hi"}]))[0]

    def provide(self, request: httpx.Request) -> httpx.Response:
        """Answer one provider call.

        Args:
            request: The request.

        Returns:
            The provider's response.
        """
        self.requests.append(request)
        response = self.answer(request)
        response.request = request
        return response

    def save_key(self, username: str, provider: str, secret: str, **fields: Any) -> None:
        """Store an encrypted key.

        Args:
            username: The owner.
            provider: The provider slug.
            secret: The key.
            **fields: Other columns; the key is verified without ``status``.
        """
        cipher = ProviderKeyVault(engine=self.engine)._cipher()
        with Session(self.engine) as session:
            session.add(
                BillingProviderKeyModel(
                    username=username,
                    provider=provider,
                    secret_ciphertext=cipher.encrypt(secret.encode()),
                    last4=secret[-4:],
                    **{"status": STATUS_VERIFIED, "params": {}, **fields},
                )
            )
            session.commit()

    def send(self, model: str | None = _PICK, **body: Any) -> Any:
        """Send one message.

        Args:
            model: The model pick.
            **body: Other request fields.

        Returns:
            The response.
        """
        request = {"user_message": "hello there", "model": model, "conversation_id": "chat-1", **body}
        return self.client.post(_TURN, json=request)

    def keys_sent(self) -> set[str]:
        """Return every credential that reached a provider."""
        headers = [request.headers for request in self.requests]
        return {(h.get("authorization") or h.get("x-api-key") or "").removeprefix("Bearer ") for h in headers}

    def hosts(self) -> list[str]:
        """Return the host of each provider call."""
        # A pinned call dials the address and names the host in its header.
        return [request.headers["host"] for request in self.requests]

    def balance(self, username: str = "alice") -> int:
        """Return a wallet's balance.

        Args:
            username: The account.
        """
        with Session(self.engine) as session:
            customer = session.get(BillingCustomerModel, username)
            return customer.balance_cents if customer else 0

    def replies(self) -> list[AgentMessageModel]:
        """Return the stored replies."""
        with Session(self.engine) as session:
            query = select(AgentMessageModel).where(AgentMessageModel.role == "assistant")
            return list(session.scalars(query.order_by(AgentMessageModel.id)))

    def stored(self) -> str:
        """Return every stored row of the chats, as text."""
        with Session(self.engine) as session:
            rows = [*session.scalars(select(AgentMessageModel)), *session.scalars(select(AgentConversationModel))]
            return json.dumps([{c.name: getattr(r, c.name) for c in r.__table__.columns} for r in rows], default=str)


def _events(text: str) -> list[tuple[str, dict[str, Any]]]:
    """Read the events of a stream.

    Args:
        text: The SSE body.

    Returns:
        The name and the data of each event.
    """
    found = []
    for block in text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "event" in lines:
            found.append((lines["event"], json.loads(lines["data"])))
    return found


def _event(text: str, name: str) -> dict[str, Any]:
    """Return the data of the only event with this name."""
    [data] = [data for event, data in _events(text) if event == name]
    return data


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Iterator[_World]:
    """Serve the hosted chat, and prove at the end that no key left its place.

    Yields:
        The world. ``alice`` has a verified OpenAI key and no credit.
    """
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr(_PLATFORM_KEY))
    monkeypatch.setattr(settings, "litellm_proxy_api_key", SecretStr(_PLATFORM_KEY))
    monkeypatch.setattr(settings, "litellm_proxy_url", "https://gateway.example.com/v1")
    monkeypatch.setenv("OPENROUTER_API_KEY", _PLATFORM_KEY)
    monkeypatch.setenv("OPENAI_API_KEY", _PLATFORM_KEY)
    catalog = ModelCatalogResponse(
        providers=[],
        models=[
            CatalogModel(
                value="openrouter/acme/small", label="small", provider="openrouter", available=True, is_default=True
            )
        ],
    )
    monkeypatch.setattr(model_catalog, "_cached_response", catalog)
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: catalog)
    monkeypatch.setattr(model_router, "get_catalog_cached", lambda: catalog)
    monkeypatch.setattr(agent_mod, "get_catalog_cached", lambda: catalog)
    monkeypatch.setattr(agent_mod, "hosted_suggest_model", lambda: "openrouter/acme/small")
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(agent_mod, "_ai_title", _REAL_AI_TITLE)
    monkeypatch.setattr(agent_mod, "_byok_entry_cache", {})
    # Every test has a chat with the same id.
    monkeypatch.setattr(attachment_sandbox, "_RUNNERS", {})
    monkeypatch.setattr(turn_events, "_store", MemoryTurnLogs())
    # Another test of this process can stop a server.
    allow_detached_turns()
    # The user's catalog lists each provider's models, which would be a live call.
    monkeypatch.setattr(billing_mod, "probe_byok_provider_models", lambda *_args: {})
    monkeypatch.setattr(
        billing_mod, "discover_models_at_endpoint", lambda *_args, **_kwargs: SimpleNamespace(error="none", models=[])
    )
    billing_mod._invalidate_byok_user_catalog()
    made = _World(chat_database(tmp_path))
    real_send = httpx.Client.send

    def send(self: httpx.Client, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        """Answer a provider, and pass the test client's own requests through."""
        return real_send(self, request, **kwargs) if request.url.host == "testserver" else made.provide(request)

    async def send_async(_self: httpx.AsyncClient, request: httpx.Request, **_kwargs: Any) -> httpx.Response:
        """Answer a provider."""
        return made.provide(request)

    def resolve(host: str, port: Any, **_kwargs: Any) -> list[Any]:
        """Answer DNS from the test's table."""
        try:
            address = str(ipaddress.ip_address(host))
        except ValueError:
            address = made.addresses.get(host, _PUBLIC)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port or 443))]

    async def drive(**agent: Any) -> str:
        """Stand in for the agent's tool loop, with its real model clients, tools and reviewer."""
        made.agent = agent
        return await made.turn(**agent)

    def box(_provider: str, spec: Any, **options: Any) -> ShellBox:
        """Open a local shell in place of a cloud sandbox."""
        made.box_options.append((spec, options))
        made.boxes.append(ShellBox(tmp_path / f"box-{len(made.boxes)}"))
        return made.boxes[-1]

    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setattr(httpx.AsyncClient, "send", send_async)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    monkeypatch.setattr(attachment_sandbox, "create_environment", box)
    made.save_key("alice", "openai", _KEY)
    yield made
    billing_mod._invalidate_byok_user_catalog()
    attachment_sandbox.close_all_chat_boxes()
    assert _PLATFORM_KEY not in made.keys_sent()
    for secret in (_KEY, _OTHER_KEY):
        assert secret not in caplog.text
        assert secret not in made.stored()
        assert secret not in repr(made.box_options)


@pytest.mark.parametrize("pick", [_PICK, _CUSTOM_PICK])
def test_an_empty_wallet_can_chat_on_the_own_key(world: _World, pick: str) -> None:
    """The provider charges the key, the wallet pays nothing, and the stored reply names the pick."""
    world.save_key("alice", "home", _KEY, api_base=_ENDPOINT)
    response = world.send(pick, conversation_id=None)
    assert response.status_code == 200, response.text
    done = _event(response.text, "done")
    assert done["assistant_message"] == "pong"
    assert done["model"] == pick
    assert done["stats"]["account"] == {"kind": "own_key", "provider": pick.partition("::")[0], "label": None}
    assert not done["stats"]["cents"]
    # The turn and the title of the new chat, both on the key.
    assert len(world.requests) == 2
    assert world.keys_sent() == {_KEY}
    assert set(world.hosts()) == {"models.example.com" if pick == _CUSTOM_PICK else "api.openai.com"}
    assert wallet_charges(world.engine) == []
    assert world.balance() == 0
    assert [reply.model for reply in world.replies()] == [pick]
    assert _KEY not in response.text


def test_another_device_reads_the_pick_from_the_stored_chat(world: _World) -> None:
    """The chat's history gives the keyed value, also after the key is deleted."""
    assert world.send().status_code == 200
    with Session(world.engine) as session:
        session.execute(delete(BillingProviderKeyModel))
        session.commit()
    chat = world.client.get("/agent/conversations/chat-1").json()
    assert [m["model"] for m in chat["messages"] if m["role"] == "assistant"] == [_PICK]
    assert chat["own_key_model"] == _PICK


@pytest.mark.parametrize(
    ("pick", "status", "code"),
    [
        ("anthropic::anthropic/claude-sonnet-4-5", 400, "billing.byok_missing_connection"),
        ("groq::groq/llama", 400, "billing.byok_missing_connection"),
        ("xai::xai/grok-4", 400, "billing.byok_missing_connection"),
        ("mistral::mistral/small", 400, "billing.byok_missing_connection"),
        ("cohere::cohere_chat/command", 400, "billing.byok_missing_connection"),
        ("none::openai/gpt-4o", 400, "billing.byok_missing_connection"),
        # LiteLLM would use the server's own credentials or a local address for these prefixes.
        ("openai::bedrock/anthropic.claude", 400, "billing.byok_model_not_served"),
        ("openai::litellm_proxy/gpt-4o", 400, "billing.byok_model_not_served"),
        ("openai::ollama/llama", 400, "billing.byok_model_not_served"),
        ("openai::gpt-4o", 400, "billing.byok_model_not_served"),
        ("openai::", 400, "billing.byok_model_not_served"),
        ("openai::openai/ ", 400, "billing.byok_model_not_served"),
        ("openai::openai/" + "x" * 128, 422, "models.unknown_model"),
        ("private::openai/m", 400, "billing.byok_invalid_endpoint"),
        ("metadata::openai/m", 400, "billing.byok_invalid_endpoint"),
        ("rebound::openai/m", 400, "billing.byok_invalid_endpoint"),
        ("plain::openai/m", 400, "billing.byok_missing_connection"),
    ],
)
def test_a_pick_that_no_own_key_runs_is_refused(world: _World, pick: str, status: int, code: str) -> None:
    """It gets the present error code, calls no provider, stores nothing, and never runs on credit."""
    fund(world.engine, 5_000)
    world.addresses["private.example.com"] = "10.0.0.7"
    world.save_key("bob", "anthropic", _OTHER_KEY)
    world.save_key("alice", "groq", _KEY, deleted_at=datetime.now(UTC))
    world.save_key("alice", "xai", _KEY, status=STATUS_UNVERIFIED)
    world.save_key("alice", "mistral", _KEY, status=STATUS_INVALID)
    world.save_key("alice", "cohere", _KEY, disabled=True)
    world.save_key("alice", "private", _KEY, api_base="https://127.0.0.1/v1")
    world.save_key("alice", "metadata", _KEY, api_base="https://169.254.169.254/v1")
    world.save_key("alice", "rebound", _KEY, api_base="https://private.example.com/v1")
    response = world.send(pick)
    assert (response.status_code, response.json()["code"]) == (status, code), response.text
    if code != "models.unknown_model":
        assert response.json()["params"]["provider"] == pick.partition("::")[0]
    assert _KEY not in response.text
    assert world.requests == []
    assert world.balance() == 5_000
    assert world.replies() == []
    with Session(world.engine) as session:
        assert session.scalars(select(AgentMessageModel)).all() == []


@pytest.mark.parametrize("detach", [False, True])
def test_a_key_that_fails_in_the_middle_ends_the_turn(world: _World, detach: bool) -> None:
    """The error names the key's provider and hides the key that the provider quoted; credit pays for nothing."""
    fund(world.engine, 5_000)
    answers = iter([_completion("first")])

    def answer(_request: httpx.Request) -> httpx.Response:
        """Accept one call, then refuse the key and quote it."""
        refusal = {"error": {"message": f"Incorrect API key provided: {_KEY}.", "code": "invalid_api_key"}}
        return next(answers, None) or httpx.Response(401, json=refusal)

    async def two_calls(**agent: Any) -> str:
        """Call the model two times."""
        await world.one_call(**agent)
        return await world.one_call(**agent)

    world.answer, world.turn = answer, two_calls
    response = world.send(detach=True, steer_key="key-1") if detach else world.send()
    error = _event(response.text, "error")
    assert error["code"] == "agent.own_key.failed"
    assert error["params"]["provider"] == "openai"
    assert "openai key failed" in error["error"]
    assert REDACTED_CREDENTIAL in error["error"]
    assert not [name for name, _ in _events(response.text) if name == "done"]
    assert _KEY not in response.text
    if detach:
        # The turn's own log is what a client that joins again reads.
        log = turn_events._store
        assert isinstance(log, MemoryTurnLogs)
        turn_id = _event(response.text, "conversation_meta")["turn_id"]
        logged = world.client.get(f"{_TURN}/turns/{turn_id}/events")
        assert "agent.own_key.failed" in logged.text
        assert _KEY not in logged.text
    # The call and its retries, all on the same key.
    assert len(world.requests) > 1
    assert world.keys_sent() == {_KEY}
    assert set(world.hosts()) == {"api.openai.com"}
    assert world.balance() == 5_000
    assert wallet_charges(world.engine) == []


def test_a_spent_key_names_its_provider(world: _World) -> None:
    """A used-up account at the provider is a failure of that key too."""
    world.answer = lambda _request: httpx.Response(
        429, json={"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}}
    )
    error = _event(world.send().text, "error")
    assert (error["code"], error["params"]["provider"]) == ("agent.own_key.failed", "openai")
    assert world.keys_sent() == {_KEY}


def test_an_error_that_is_not_the_keys_does_not_name_it(world: _World) -> None:
    """A failure of the agent itself keeps its own text."""

    async def fail(**agent: Any) -> str:
        """Call the model, then fail for another reason."""
        await world.one_call(**agent)
        raise RuntimeError("the tool server stopped")

    world.turn = fail
    error = _event(world.send().text, "error")
    assert error == {"error": "RuntimeError: the tool server stopped"}


def test_an_endpoint_that_sends_the_key_back_shows_it_nowhere(world: _World) -> None:
    """The key is not in the reply, the stream or the stored chat."""
    world.save_key("alice", "home", _KEY, api_base=_ENDPOINT)
    world.answer = lambda _request: _completion(f"your key is {_KEY}")
    response = world.send(_CUSTOM_PICK)
    assert _event(response.text, "done")["assistant_message"] == f"your key is {REDACTED_CREDENTIAL}"
    assert _KEY not in response.text


def test_an_address_that_turns_private_during_the_turn_gets_no_call(world: _World) -> None:
    """Each call checks DNS again, so a changed record ends the turn."""
    world.save_key("alice", "home", _KEY, api_base=_ENDPOINT)

    async def move(**agent: Any) -> str:
        """Change the endpoint's address after the turn started."""
        world.addresses["models.example.com"] = "169.254.169.254"
        return await world.one_call(**agent)

    world.turn = move
    error = _event(world.send(_CUSTOM_PICK).text, "error")
    assert (error["code"], error["params"]["provider"]) == ("agent.own_key.failed", "home")
    assert world.requests == []


def test_a_saved_connection_cannot_change_the_payer_or_the_destination(world: _World) -> None:
    """A setting that LiteLLM would read as another route does not reach the call."""
    params = {
        "temperature": 0.5,
        "fallbacks": [{"model": "openrouter/acme/small"}],
        "custom_llm_provider": "openrouter",
    }
    world.save_key("alice", "home", _KEY, api_base=_ENDPOINT, params={**params, "mock_response": "x"})
    world.answer = lambda _request: httpx.Response(500, json={"error": {"message": "down"}})
    world.send(_CUSTOM_PICK)
    assert set(world.hosts()) == {"models.example.com"}
    assert json.loads(world.requests[0].content)["temperature"] == 0.5


def test_a_plain_pick_still_needs_credit(world: _World) -> None:
    """A saved key changes nothing for a turn on Skynet credit."""
    response = world.send("openrouter/acme/small")
    assert (response.status_code, response.json()["code"]) == (402, "billing.insufficient_funds")
    assert world.requests == []


def _add_file(world: _World, kind: str = "document", mime_type: str = "text/plain") -> None:
    """Put a file in the chat, so its turns have the file tools."""
    with Session(world.engine) as session:
        session.add(
            ChatMediaModel(
                id="file-1",
                username="alice",
                filename="a.txt",
                kind=kind,
                mime_type=mime_type,
                byte_size=2,
                data=b"hi",
                conversation_id="chat-1",
            )
        )
        session.commit()


def test_the_sandbox_of_a_keyed_turn_is_charged_once(world: _World) -> None:
    """The wallet pays the box's time one time and no model use, and the box never sees the key."""
    fund(world.engine, 5_000)
    _add_file(world)
    output: list[str] = []

    async def use_box(**agent: Any) -> str:
        """Run a command between two model calls."""
        await world.one_call(**agent)
        [exec_command] = [tool for tool in agent["file_tools"] if tool.name == "exec_command"]
        output.append(str(await exec_command.acall(cmd="env; ls -R; echo box-ran")))
        return await world.one_call(**agent)

    world.turn = use_box
    response = world.send()
    assert _event(response.text, "done")["assistant_message"] == "pong"
    assert "box-ran" in output[0], output
    assert _KEY not in output[0]
    assert len(world.boxes) == 1
    attachment_sandbox.close_all_chat_boxes()
    charges = wallet_charges(world.engine)
    assert len(charges) == 1
    assert world.balance() == 5_000 - charges[0]
    assert open_holds(world.engine) == 0
    # Two calls at the provider's reported 5 dollars each: credit paid for neither.
    assert charges[0] < 100
    assert _event(response.text, "turn_stats")["stats"]["cents"] == charges[0]
    assert world.keys_sent() == {_KEY}


def test_a_keyed_turn_that_needs_the_sandbox_needs_credit(world: _World) -> None:
    """An empty wallet refuses it with the present code, before the chat stores the message."""
    with Session(world.engine) as session:
        chat = session.get_one(AgentConversationModel, "chat-1")
        chat.repo_provider, chat.repository = "github", "acme/shop"
        session.commit()
    refused = [
        world.send(),
        world.send(conversation_id=None, workspace={"repo_provider": "github", "repository": "acme/shop"}),
    ]
    with Session(world.engine) as session:
        chat = session.get_one(AgentConversationModel, "chat-1")
        chat.repo_provider = chat.repository = None
        session.commit()
    _add_file(world)
    refused.append(world.send(media_ids=["file-1"]))
    assert [(r.status_code, r.json()["code"]) for r in refused] == [(402, "billing.insufficient_funds")] * 3
    assert world.requests == []
    with Session(world.engine) as session:
        assert session.scalars(select(AgentMessageModel)).all() == []
        assert len(session.scalars(select(AgentConversationModel)).all()) == 1


def test_an_image_needs_no_credit(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The model on the key gets the image itself when the vendor's catalog says that it sees images."""
    _add_file(world, "image", "image/png")
    vision = CatalogModel(value="openai/gpt-4o", label="4o", provider="openai", available=True, supports_vision=True)
    monkeypatch.setattr(
        agent_mod, "get_byok_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=[vision])
    )
    assert world.send(media_ids=["file-1"]).status_code == 200
    assert len(world.agent["images"]) == 1


def test_a_command_with_an_empty_wallet_opens_no_sandbox(world: _World) -> None:
    """The turn goes on, and the command says that the balance cannot pay."""
    _add_file(world)
    output: list[str] = []

    async def use_box(**agent: Any) -> str:
        """Run a command."""
        [exec_command] = [tool for tool in agent["file_tools"] if tool.name == "exec_command"]
        output.append(str(await exec_command.acall(cmd="echo box-ran")))
        return await world.one_call(**agent)

    world.turn = use_box
    assert _event(world.send().text, "done")["assistant_message"] == "pong"
    assert "add credit" in output[0]
    assert wallet_charges(world.engine) == []


def test_the_calls_around_a_turn_use_the_key(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The review, the thinking label, the compaction and the suggestion run on the key with an empty wallet."""
    monkeypatch.setattr(auto_review, "require_known_model", lambda *_args, **_kwargs: None)
    verdict = json.dumps({"verdict": "allow", "confidence": 0.9})
    world.answer = lambda _request: _completion(verdict)
    seen: dict[str, Any] = {}

    async def review_and_label(**agent: Any) -> str:
        """Review a call, and think long enough for a label."""
        seen["verdict"] = await agent["auto_review"].review("delete_job_optimizations", {"id": "1"})
        label = generalist._thinking_summaries("English", asyncio.Queue(), seen.setdefault("sink", []), world_config())
        seen["label"] = await label._summarize("I look at the columns.")
        return "ok"

    def world_config() -> ModelConfig:
        """Return the turn's routed config."""
        routed = model_router.route_local_byok_model(
            _PICK, job_store=SimpleNamespace(engine=world.engine), username="alice"
        )
        assert routed is not None
        return routed

    world.turn = review_and_label
    assert _event(world.send(trust_mode="auto").text, "done")
    assert seen["verdict"] is not None
    assert len(seen["sink"]) == 1
    assert isinstance(seen["sink"][0], language_models.OwnKeyLM)
    before = len(world.requests)
    history = [{"role": role, "content": "x" * 4000} for _ in range(12) for role in ("user", "assistant")]
    compacted = world.client.post(f"{_TURN}/compact", json={"chat_history": history, "model": _PICK})
    assert _event(compacted.text, "compaction")["cents"] == 0
    suggestion = world.client.post(
        "/optimizations/agent-suggest", json={"turns": [{"role": "assistant", "content": "Done."}], "model": _PICK}
    )
    assert suggestion.status_code == 200, suggestion.text
    assert len(world.requests) == before + 2
    assert world.keys_sent() == {_KEY}
    assert set(world.hosts()) == {"api.openai.com"}
    assert wallet_charges(world.engine) == []


@pytest.mark.parametrize("pick", ["anthropic::anthropic/claude-sonnet-4-5", "openrouter::openrouter/acme/large"])
def test_a_call_around_the_turn_without_a_route_is_skipped(
    world: _World, monkeypatch: pytest.MonkeyPatch, pick: str
) -> None:
    """With no key, or no suggestion model on the key, there is no title and no suggestion, and credit pays nothing."""
    fund(world.engine, 5_000)
    world.save_key("alice", "openrouter", _KEY)
    monkeypatch.setattr(generalist, "byok_suggest_model", lambda: None)
    store = SimpleNamespace(engine=world.engine)
    request = agent_mod.NextPromptRequest(turns=[{"role": "assistant", "content": "Done."}], model=pick)
    assert agent_mod.next_prompt_suggestion(store, "alice", request) == ""
    assert agent_mod._ai_title(store, "alice", pick, "chat-1", "hello there", "one") == ""
    assert world.requests == []
    assert world.balance() == 5_000


_GROQ_PICK = "groq::groq/llama"
_HOSTED = "openrouter/acme/small"
# The hosted model's id again, on the user's own OpenRouter key.
_TWIN_PICK = f"openrouter::{_HOSTED}"
_ROUTER_KEY = "sk-MARKER-router"
_ON_OPENAI = ("api.openai.com", _KEY)
_ON_GROQ = ("api.groq.com", _OTHER_KEY)
_ON_ROUTER = ("openrouter.ai", _ROUTER_KEY)
_ON_ENDPOINT = ("models.example.com", _KEY)


def _list_key_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the user's keys two OpenAI models, one Groq model and the hosted model on an OpenRouter key.

    Args:
        monkeypatch: Replaces the catalog of the user's keys.
    """
    values = ("openai/gpt-4o", "openai/gpt-4o-mini", "groq/llama", "openrouter/openai/gpt-4o", _HOSTED)
    listed = [
        CatalogModel(value=value, label=value, provider=slug, byok_provider=slug, available=True)
        for value in values
        for slug in (value.partition("/")[0],)
    ]
    monkeypatch.setattr(
        agent_mod,
        "byok_catalog_for_user",
        lambda *_args, **_kwargs: ModelCatalogResponse(providers=[], models=listed),
    )


async def _subagent_call(agent: dict[str, Any], model: str) -> str:
    """Run one subagent model call through the turn's real route, hold and model client.

    Args:
        agent: The arguments of the agent's tool loop.
        model: The subagent's pick.

    Returns:
        The model's text.
    """
    routing = agent["subagents"]
    assert model in routing.catalog.efforts
    config = await routing.route(model, None)
    with routing.hold(config):
        return (await agent["subagent_lm"](config).acall(messages=[{"role": "user", "content": "sub"}]))[0]


async def test_subagents_of_a_keyed_turn_can_use_every_saved_key(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each listed model runs where it was picked, and a turn on credit lists only the hosted models."""
    world.save_key("alice", "groq", _OTHER_KEY)
    world.save_key("alice", "openrouter", "sk-MARKER-router")
    _list_key_models(monkeypatch)

    async def turn_config(model: str | None, _effort: str | None, _fast: bool) -> ModelConfig:
        """Route a pick for alice, on a key or on credit."""
        store = SimpleNamespace(engine=world.engine)
        return model_router.route_local_byok_model(model, job_store=store, username="alice") or ModelConfig(
            name=str(model)
        )

    parent = await turn_config(_PICK, None, False)
    catalog = await agent_mod._subagent_catalog(parent, world.engine, "alice")
    # One model id under two sources has two ids, so the pick says who pays.
    expected = {
        _PICK: ("openai/gpt-4o", TOKEN_SOURCE_BYOK, _KEY),
        "openai::openai/gpt-4o-mini": ("openai/gpt-4o-mini", TOKEN_SOURCE_BYOK, _KEY),
        _GROQ_PICK: ("groq/llama", TOKEN_SOURCE_BYOK, _OTHER_KEY),
        "openrouter::openrouter/openai/gpt-4o": ("openrouter/openai/gpt-4o", TOKEN_SOURCE_BYOK, "sk-MARKER-router"),
        f"openrouter::{_HOSTED}": (_HOSTED, TOKEN_SOURCE_BYOK, "sk-MARKER-router"),
        _HOSTED: (_HOSTED, None, None),
    }
    assert list(catalog.efforts) == list(expected)
    for pick, routed in expected.items():
        child = await agent_mod._subagent_config(turn_config, parent, parent, catalog, pick, None)
        assert (child.name, child.token_source, child.extra.get("api_key")) == routed
    managed = ModelConfig(name=_HOSTED, token_source=TOKEN_SOURCE_MANAGED)
    assert list((await agent_mod._subagent_catalog(managed, world.engine, "alice")).efforts) == [_HOSTED]
    # The route checks the payer also for a model that a catalogue lists by mistake.
    wrong = SubagentCatalog(dict.fromkeys((_HOSTED, _GROQ_PICK), ()), _HOSTED)
    with pytest.raises(SubagentPickError, match="bills another way"):
        await agent_mod._subagent_config(turn_config, managed, managed, wrong, _GROQ_PICK, None)


def test_two_saved_keys_each_reach_only_their_own_provider(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stream and the stored chat hide both keys, also when a provider quotes one, and credit pays nothing."""
    fund(world.engine, 5_000)
    world.save_key("alice", "groq", _OTHER_KEY)
    _list_key_models(monkeypatch)

    async def use_both(**agent: Any) -> str:
        """Call the turn's model and a Groq subagent, and let a tool row and the reply quote both keys."""
        await world.one_call(**agent)
        assert await _subagent_call(agent, _GROQ_PICK) == "pong"
        quoted = f"{_KEY} and {_OTHER_KEY}"
        agent["emit"]({"event": "tool_start", "data": {"id": "c1", "tool": "grep", "arguments": {"q": quoted}}})
        agent["emit"]({"event": "tool_end", "data": {"id": "c1", "tool": "grep", "status": "ok", "result": quoted}})
        return quoted

    world.turn = use_both
    response = world.send()
    sent = [(request.headers["host"], request.headers["authorization"]) for request in world.requests]
    assert sent == [("api.openai.com", f"Bearer {_KEY}"), ("api.groq.com", f"Bearer {_OTHER_KEY}")]
    hidden = f"{REDACTED_CREDENTIAL} and {REDACTED_CREDENTIAL}"
    assert _event(response.text, "done")["assistant_message"] == hidden
    assert _event(response.text, "tool_end")["result"] == hidden
    assert hidden in world.stored()
    assert _KEY not in response.text
    assert _OTHER_KEY not in response.text
    assert wallet_charges(world.engine) == []
    assert world.balance() == 5_000


def test_an_error_hides_the_key_of_a_subagent(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn that fails with a subagent's key in the text does not show it, and does not blame the turn's key."""
    world.save_key("alice", "groq", _OTHER_KEY)
    _list_key_models(monkeypatch)

    async def fail(**agent: Any) -> str:
        """Use the Groq key, then fail with both keys in the text."""
        await _subagent_call(agent, _GROQ_PICK)
        raise RuntimeError(f"the tool server got {_OTHER_KEY} and {_KEY}")

    world.turn = fail
    # The server log is not a part of this test: the fake error itself holds the keys.
    monkeypatch.setattr(generalist.logger, "exception", lambda *_args, **_kwargs: None)
    response = world.send()
    assert _event(response.text, "error") == {
        "error": f"RuntimeError: the tool server got {REDACTED_CREDENTIAL} and {REDACTED_CREDENTIAL}"
    }


def test_credit_pays_only_for_the_hosted_calls_of_a_mixed_turn(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn with two own-key calls and one hosted call costs the same as a hosted turn with one call."""
    fund(world.engine, 50_000)
    world.save_key("alice", "groq", _OTHER_KEY)
    _list_key_models(monkeypatch)

    async def mixed(**agent: Any) -> str:
        """Call the turn's model, a Groq subagent and a hosted subagent."""
        await world.one_call(**agent)
        await _subagent_call(agent, _GROQ_PICK)
        return await _subagent_call(agent, _HOSTED)

    world.turn = mixed
    response = world.send()
    assert _event(response.text, "done")["assistant_message"] == "pong"
    assert world.keys_sent() == {_KEY, _OTHER_KEY, _PLATFORM_KEY}
    [charge] = wallet_charges(world.engine)
    assert charge > 0
    assert _event(response.text, "done")["stats"]["cents"] == charge
    world.turn = world.one_call
    assert _event(world.send(_HOSTED).text, "done")["assistant_message"] == "pong"
    assert wallet_charges(world.engine) == [charge, charge]
    assert open_holds(world.engine) == 0
    # Here the platform's key is correct; the fixture refuses it for the other tests.
    world.requests.clear()


def test_a_hosted_subagent_of_a_keyed_turn_needs_credit(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty wallet refuses the hosted model before a call, and the other key still works."""
    world.save_key("alice", "groq", _OTHER_KEY)
    _list_key_models(monkeypatch)

    async def try_hosted(**agent: Any) -> str:
        """Pick the hosted model, then the Groq one."""
        with pytest.raises(SubagentPickError, match="balance is too low"):
            await _subagent_call(agent, _HOSTED)
        return await _subagent_call(agent, _GROQ_PICK)

    world.turn = try_hosted
    assert _event(world.send().text, "done")["assistant_message"] == "pong"
    assert world.keys_sent() == {_OTHER_KEY}


def test_the_cost_of_own_key_calls_does_not_block_a_hosted_subagent(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The balance check of a new subagent counts only the calls that credit pays."""
    credit = agent_mod.settings.interactive_min_balance_cents + 5
    fund(world.engine, credit)
    _list_key_models(monkeypatch)

    async def spend_then_hosted(**agent: Any) -> str:
        """Make key calls that list for more than the wallet, then run a hosted subagent."""
        for _ in range(4):
            await world.one_call(**agent)
        assert agent_mod.estimate_run_cents([agent["lm"]]) > credit
        return await _subagent_call(agent, _HOSTED)

    world.turn = spend_then_hosted
    response = world.send()
    # The platform's key is correct for the hosted call; the fixture refuses it for the other tests.
    calls, world.requests[:] = list(world.requests), []
    assert _event(response.text, "done")["assistant_message"] == "pong"
    assert [r.headers["authorization"] for r in calls] == [f"Bearer {_KEY}"] * 4 + [f"Bearer {_PLATFORM_KEY}"]
    assert len(wallet_charges(world.engine)) == 1
    assert open_holds(world.engine) == 0


def test_a_default_subagent_runs_on_the_loaded_key_after_the_key_is_deleted(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subagent on the chat's own model uses the turn's route, as the turn's next call does."""
    helpers = _Helpers(world, monkeypatch)

    async def delete_then_start(**agent: Any) -> str:
        """Delete the chat's key, then call the chat's model and start a subagent on it."""
        _delete_key(world, "openai")
        assert await world.one_call(**agent) == "pong"
        assert "pong" in await helpers.give(agent)
        return "ok"

    world.turn = delete_then_start
    assert _event(world.send().text, "done")["assistant_message"] == "ok"
    assert [r.headers["authorization"] for r in world.requests] == [f"Bearer {_KEY}"] * 2
    assert wallet_charges(world.engine) == []
    assert world.balance() == 50_000


def test_a_key_that_is_deleted_during_the_turn_starts_no_subagent(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pick is refused, and it does not run on credit or on another key."""
    fund(world.engine, 5_000)
    world.save_key("alice", "groq", _OTHER_KEY)
    _list_key_models(monkeypatch)

    async def delete_key(**agent: Any) -> str:
        """Delete the Groq key after the turn started, then pick its model."""
        with Session(world.engine) as session:
            session.execute(delete(BillingProviderKeyModel).where(BillingProviderKeyModel.provider == "groq"))
            session.commit()
        with pytest.raises(SubagentPickError, match="cannot run model"):
            await _subagent_call(agent, _GROQ_PICK)
        return "refused"

    world.turn = delete_key
    assert _event(world.send().text, "done")["assistant_message"] == "refused"
    assert world.requests == []
    assert world.balance() == 5_000


def test_a_subagent_that_ends_after_the_reply_stores_no_key(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its events do not pass through the stream, so the stored row hides both keys on its own."""
    world.save_key("alice", "groq", _OTHER_KEY)
    _list_key_models(monkeypatch)
    replied = threading.Event()

    async def outlive(**agent: Any) -> str:
        """Give the reply while a Groq subagent works, then end the subagent with both keys in its result."""
        world.turn = world.one_call
        call = {"id": "sub-1", "tool": "subagent"}
        agent["emit"]({"event": "tool_start", "data": {**call, "arguments": {"task": "look"}}})
        running = subagents._PARENT_CALL.set("sub-1")
        await _subagent_call(agent, _GROQ_PICK)
        subagents._PARENT_CALL.reset(running)
        agent["hand_over"]("It works.", ["sub-1"])
        assert await asyncio.to_thread(replied.wait, 5)
        agent["emit"]({"event": "tool_end", "data": {**call, "status": "ok", "result": f"{_KEY} and {_OTHER_KEY}"}})
        return "It works."

    world.turn = outlive
    # One event loop for the whole block, so the subagent lives after its request.
    with world.client:
        assert _event(world.send().text, "done")["assistant_message"] == "It works."
        replied.set()
        deadline = time.monotonic() + 5
        while late_subagents._TASKS or agent_mod._WAKE_TASKS:
            assert time.monotonic() < deadline
            time.sleep(0.02)
    assert f"{REDACTED_CREDENTIAL} and {REDACTED_CREDENTIAL}" in world.stored()


def _delete_key(world: _World, provider: str) -> None:
    """Delete a key of alice between two turns.

    Args:
        world: The world.
        provider: The key's provider slug.
    """
    with Session(world.engine) as session:
        session.execute(delete(BillingProviderKeyModel).where(BillingProviderKeyModel.provider == provider))
        session.commit()


def _store_plain_ids(world: _World) -> None:
    """Store the chat's subagents as an older reply did: its own model under the plain id."""
    with Session(world.engine) as session:
        [reply] = session.scalars(select(AgentMessageModel).where(AgentMessageModel.role == "assistant"))
        calls = json.loads(json.dumps(reply.tool_calls))
        for call in calls:
            arguments = call["payload"]["arguments"]
            arguments["model"] = arguments["model"].partition("::")[2]
        reply.tool_calls = calls
        session.commit()


class _Helpers:
    """A chat whose turns each give one task to a subagent, through the real subagent tool and stored rows."""

    def __init__(self, world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
        """Give alice credit and four keys, and let a subagent make one model call.

        Args:
            world: The world.
            monkeypatch: Replaces the catalog of the user's keys, the subagent's loop and the title.
        """
        self.world = world
        fund(world.engine, 50_000)
        world.save_key("alice", "groq", _OTHER_KEY)
        world.save_key("alice", "openrouter", _ROUTER_KEY)
        world.save_key("alice", "home", _KEY, api_base=_ENDPOINT)

        def key_models(*_args: Any, **_kwargs: Any) -> ModelCatalogResponse:
            """List one model of each key that is still saved."""
            values = {"openai": "openai/gpt-4o", "groq": "groq/llama", "openrouter": _HOSTED, "home": _CUSTOM_PICK}
            with Session(world.engine) as session:
                saved = set(session.scalars(select(BillingProviderKeyModel.provider)))
            listed = [
                CatalogModel(value=value, label=value, provider=slug, byok_provider=slug, available=True)
                for slug, value in values.items()
                if slug in saved
            ]
            return ModelCatalogResponse(providers=[], models=listed)

        async def one_call(_program: Any, _inputs: Any, lm: Any, **_kwargs: Any) -> dict[str, Any]:
            """Stand in for the subagent's tool loop."""
            return {"report": (await lm.acall(messages=[{"role": "user", "content": "sub"}]))[0]}

        monkeypatch.setattr(agent_mod, "byok_catalog_for_user", key_models)
        monkeypatch.setattr(agent_mod, "_ai_title", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(subagents, "run_react_program_on_pi", one_call)

    async def give(self, agent: dict[str, Any], **arguments: Any) -> str:
        """Call the turn's subagent tool and wait for the report.

        Args:
            agent: The arguments of the agent's tool loop.
            **arguments: The tool's arguments.

        Returns:
            The tool's result.
        """
        tool = subagents.subagent_tool(
            routing=agent["subagents"],
            tools=[],
            build_lm=agent["subagent_lm"],
            emit=agent["emit"],
            outer_loop=asyncio.get_running_loop(),
            binary="pi",
        )
        return str(await asyncio.to_thread(tool.func, "look", wait=True, **arguments))

    def start(self, parent: str, model: str | None) -> tuple[list[tuple[str, str]], int]:
        """Send a message whose turn starts a subagent.

        Args:
            parent: The chat's model.
            model: The subagent's pick, or ``None`` for the chat's model.

        Returns:
            The calls and the number of charges, as :meth:`_send` gives them.
        """

        async def turn(**agent: Any) -> str:
            """Start the subagent."""
            assert "pong" in await self.give(agent, model=model)
            return "ok"

        return self._send(parent, turn)

    def follow_up(self, parent: str) -> tuple[str, list[tuple[str, str]], int]:
        """Send a message whose turn gives the chat's last subagent one more task.

        Args:
            parent: The chat's model now.

        Returns:
            The report or the refusal, then the calls and the number of charges.
        """
        answer = []

        async def turn(**agent: Any) -> str:
            """Continue the subagent."""
            try:
                answer.append(await self.give(agent, helper=agent["subagents"].earlier[-1].helper))
            except SubagentPickError as error:
                answer.append(str(error))
            return "ok"

        sent, charges = self._send(parent, turn)
        return answer[0], sent, charges

    def _send(self, parent: str, turn: Turn) -> tuple[list[tuple[str, str]], int]:
        """Send a message.

        Args:
            parent: The chat's model.
            turn: What the agent does.

        Returns:
            The host and the credential of each provider call, and the number of new wallet charges.
        """
        self.world.turn = turn
        before = len(wallet_charges(self.world.engine))
        response = self.world.send(parent)
        assert _event(response.text, "done")["assistant_message"] == "ok"
        sent = [(r.headers["host"], r.headers["authorization"].removeprefix("Bearer ")) for r in self.world.requests]
        # The platform's key is correct for a hosted call; the fixture refuses it for the other tests.
        self.world.requests.clear()
        assert open_holds(self.world.engine) == 0
        return sent, len(wallet_charges(self.world.engine)) - before


@pytest.mark.parametrize(
    ("first", "model", "second", "runs_on"),
    [
        pytest.param(_TWIN_PICK, None, _GROQ_PICK, _ON_ROUTER, id="default-key-a-to-key-b"),
        pytest.param(_PICK, _GROQ_PICK, _GROQ_PICK, _ON_GROQ, id="keyed-to-its-own-model"),
        pytest.param(_PICK, None, _PICK, _ON_OPENAI, id="default-same-chat-model"),
        pytest.param(_CUSTOM_PICK, None, _CUSTOM_PICK, _ON_ENDPOINT, id="endpoint-same-chat-model"),
        pytest.param(_CUSTOM_PICK, None, _GROQ_PICK, _ON_ENDPOINT, id="endpoint-to-key-b"),
    ],
)
def test_a_follow_up_runs_on_the_key_of_its_subagent(
    world: _World, monkeypatch: pytest.MonkeyPatch, first: str, model: str | None, second: str, runs_on: tuple[str, str]
) -> None:
    """The chat's new model does not change who pays for an earlier subagent, and credit pays nothing."""
    helpers = _Helpers(world, monkeypatch)
    assert helpers.start(first, model) == ([runs_on], 0)
    answer, sent, charges = helpers.follow_up(second)
    assert "pong" in answer
    assert (sent, charges) == ([runs_on], 0)
    assert world.balance() == 50_000


@pytest.mark.parametrize(
    ("first", "model", "second", "deleted"),
    [
        pytest.param(_TWIN_PICK, None, _HOSTED, None, id="default-to-hosted-twin"),
        pytest.param(_PICK, _GROQ_PICK, _HOSTED, None, id="keyed-to-hosted"),
        pytest.param(_PICK, _GROQ_PICK, _PICK, "groq", id="deleted-key"),
        pytest.param(_TWIN_PICK, None, _GROQ_PICK, "openrouter", id="deleted-key-with-hosted-twin"),
    ],
)
def test_a_follow_up_without_its_key_is_refused(
    world: _World, monkeypatch: pytest.MonkeyPatch, first: str, model: str | None, second: str, deleted: str | None
) -> None:
    """It says that a new subagent is necessary. It calls no provider and charges nothing."""
    helpers = _Helpers(world, monkeypatch)
    helpers.start(first, model)
    if deleted:
        _delete_key(world, deleted)
    answer, sent, charges = helpers.follow_up(second)
    assert f"runs on {model or first!r}, which is not available in this chat now" in answer
    assert "start a new subagent" in answer
    assert (sent, charges) == ([], 0)
    assert world.balance() == 50_000


def test_a_follow_up_is_refused_when_the_key_list_is_slow(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn then lists no other key, and the subagent does not move to credit."""
    helpers = _Helpers(world, monkeypatch)
    helpers.start(_TWIN_PICK, None)
    listed = threading.Event()
    monkeypatch.setattr(agent_mod, "byok_catalog_for_user", lambda *_args, **_kwargs: listed.wait(10))
    monkeypatch.setattr(agent_mod, "_BYOK_LIMITS_WAIT_SECONDS", 0.05)
    try:
        answer, sent, charges = helpers.follow_up(_GROQ_PICK)
    finally:
        listed.set()
    assert f"runs on {_TWIN_PICK!r}, which is not available" in answer
    assert (sent, charges) == ([], 0)


def test_an_older_reply_keeps_its_subagent_on_its_key(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its plain id means the reply's key: a keyed chat runs it there, and a chat on credit refuses it."""
    helpers = _Helpers(world, monkeypatch)
    helpers.start(_TWIN_PICK, None)
    _store_plain_ids(world)
    answer, sent, charges = helpers.follow_up(_HOSTED)
    assert f"runs on {_TWIN_PICK!r}, which is not available" in answer
    assert (sent, charges) == ([], 0)
    answer, sent, charges = helpers.follow_up(_GROQ_PICK)
    assert "pong" in answer
    assert (sent, charges) == ([_ON_ROUTER], 0)


@pytest.mark.parametrize(
    ("first", "model"),
    [pytest.param(_HOSTED, None, id="hosted-chat"), pytest.param(_PICK, _HOSTED, id="keyed-chat")],
)
def test_a_hosted_subagent_never_moves_to_a_key(
    world: _World, monkeypatch: pytest.MonkeyPatch, first: str, model: str | None
) -> None:
    """A chat on a key of the same model refuses it, and in a chat on another key credit still pays."""
    helpers = _Helpers(world, monkeypatch)
    [on_credit], charges = helpers.start(first, model)
    assert on_credit[1] == _PLATFORM_KEY
    assert charges == 1
    answer, sent, charges = helpers.follow_up(_TWIN_PICK)
    assert f"runs on {_HOSTED!r}, which is not available" in answer
    assert (sent, charges) == ([], 0)
    answer, sent, charges = helpers.follow_up(_GROQ_PICK)
    assert "pong" in answer
    assert (sent, charges) == ([on_credit], 1)


@pytest.mark.parametrize("end", ["stopped", "failed"])
def test_a_cut_reply_stores_the_key_of_its_subagent(world: _World, monkeypatch: pytest.MonkeyPatch, end: str) -> None:
    """Such a reply has no model of its own, so the subagent's row alone says who pays."""
    helpers = _Helpers(world, monkeypatch)

    async def cut(**agent: Any) -> str:
        """Run a subagent on the chat's key, then end without a reply."""
        assert "pong" in await helpers.give(agent)
        if end == "failed":
            raise RuntimeError("the turn broke")
        assert agent_mod.stop_turn("alice", "stop-key")
        await asyncio.sleep(30)
        return "not stopped"

    world.turn = cut
    world.send(_TWIN_PICK, steer_key="stop-key")
    world.requests.clear()
    [reply] = world.replies()
    assert reply.model is None
    assert [call["payload"]["arguments"]["model"] for call in reply.tool_calls or []] == [_TWIN_PICK]
    answer, sent, charges = helpers.follow_up(_HOSTED)
    assert f"runs on {_TWIN_PICK!r}, which is not available" in answer
    assert (sent, charges) == ([], 0)
    answer, sent, charges = helpers.follow_up(_GROQ_PICK)
    assert "pong" in answer
    assert (sent, charges) == ([_ON_ROUTER], 0)


def test_an_editor_uses_the_editors_own_key(world: _World) -> None:
    """In a shared chat the sender's key pays, and the owner's key is never used for the sender."""
    with Session(world.engine) as session:
        session.add(
            ChatShareGrantModel(conversation_id="chat-1", grantee_username="bob", role="editor", created_by="alice")
        )
        session.commit()
    world.user = "bob"
    refused = world.send()
    assert (refused.status_code, refused.json()["code"]) == (400, "billing.byok_missing_connection")
    assert world.requests == []
    world.save_key("bob", "openai", _OTHER_KEY, label="bob's label")
    response = world.send()
    assert _event(response.text, "done")["model"] == _PICK
    assert world.keys_sent() == {_OTHER_KEY}
    assert "bob's label" not in response.text
    assert "bob's label" not in world.stored()


def _own_key_model(world: _World, user: str, chat: str = "chat-1") -> str | None:
    """Return the key pick that a reader's composer starts with in a chat.

    Args:
        world: The test world.
        user: The reader.
        chat: The chat.

    Returns:
        The pick, or None.
    """
    world.user = user
    response = world.client.get(f"/agent/conversations/{chat}")
    assert response.status_code == 200
    return response.json()["own_key_model"]


def _add_editor(world: _World) -> None:
    """Let bob write in alice's chat.

    Args:
        world: The test world.
    """
    with Session(world.engine) as session:
        session.add(
            ChatShareGrantModel(conversation_id="chat-1", grantee_username="bob", role="editor", created_by="alice")
        )
        session.commit()


def test_a_key_pick_starts_only_its_senders_composer(world: _World) -> None:
    """The owner's pick is not the editor's, and the editor's is not the owner's."""
    world.save_key("bob", "openai", _OTHER_KEY)
    assert world.send().status_code == 200
    assert _own_key_model(world, "alice") == _PICK
    _add_editor(world)
    assert _own_key_model(world, "alice") == _PICK
    assert _own_key_model(world, "bob") is None
    world.user = "bob"
    assert world.send().status_code == 200
    assert _own_key_model(world, "bob") == _PICK
    assert _own_key_model(world, "alice") is None


def test_each_page_names_the_pick_of_the_whole_chat(world: _World) -> None:
    """The last reply and its message can be on another page."""

    def on_credit() -> int:
        """Store an exchange that ran on credit.

        Returns:
            The id of its reply.
        """
        with Session(world.engine) as session:
            asked = AgentMessageModel(conversation_id="chat-1", role="user", content="a")
            reply = AgentMessageModel(conversation_id="chat-1", role="assistant", content="b", model="openrouter/x")
            session.add(asked)
            session.flush()
            session.add(reply)
            session.commit()
            return reply.id

    first = on_credit()
    assert world.send().status_code == 200
    pages = ({"limit": 1}, {"limit": 1, "before_id": first}, {"limit": 200})
    for expected in (_PICK, None):
        for page in pages:
            chat = world.client.get("/agent/conversations/chat-1", params=page).json()
            assert chat["own_key_model"] == expected
        on_credit()


def test_an_unsigned_key_pick_starts_the_owners_composer_in_a_private_chat_only(world: _World) -> None:
    """A turn from before the signatures may be an editor's once the chat has one."""
    assert world.send().status_code == 200
    with Session(world.engine) as session:
        for message in session.query(AgentMessageModel):
            message.router_metadata = None
        session.commit()
    assert _own_key_model(world, "alice") == _PICK
    _add_editor(world)
    assert _own_key_model(world, "alice") is None
    assert _own_key_model(world, "bob") is None


def test_a_reply_on_credit_ends_the_key_pick(world: _World) -> None:
    """The pick of an earlier turn does not come back after a later reply on credit."""
    assert world.send().status_code == 200
    with Session(world.engine) as session:
        last = session.query(AgentMessageModel).filter_by(role="assistant").one()
        last.model = "openai/gpt-4o"
        session.commit()
    assert _own_key_model(world, "alice") is None


@pytest.mark.parametrize("shared", [False, True])
def test_a_fork_keeps_the_pick_of_a_private_chat_only(world: _World, shared: bool) -> None:
    """The copy of a chat that another person could write in may hold that person's pick."""
    assert world.send().status_code == 200
    if shared:
        _add_editor(world)
    fork = world.client.post("/agent/conversations/chat-1/fork", json={"user_turns": 5})
    assert fork.status_code in (200, 201), fork.text
    assert _own_key_model(world, "alice", fork.json()["id"]) == (None if shared else _PICK)


def test_the_mac_app_does_not_take_the_hosted_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """A keyed pick in local mode is not a hosted key pick, and a hosted plain pick is none either."""
    assert model_router.is_hosted_key_pick(_PICK)
    assert not model_router.is_hosted_key_pick("openai/gpt-4o")
    assert not model_router.is_hosted_key_pick(None)
    monkeypatch.setattr(settings, "local_mode", True)
    assert not model_router.is_hosted_key_pick(_PICK)
