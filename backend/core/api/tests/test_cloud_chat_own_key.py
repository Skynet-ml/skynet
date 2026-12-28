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
from ...service_gateway.agents import attachment_sandbox, auto_review, generalist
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
from ..routers import turn_events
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


async def test_subagents_stay_on_the_turns_key(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The catalogue lists only that key's models, and a pick on credit or on another key is refused."""
    world.save_key("alice", "groq", _KEY)
    listed = [
        CatalogModel(value=value, label=value, provider=slug, byok_provider=slug, available=True)
        for slug, value in (("openai", "openai/gpt-4o"), ("openai", "openai/gpt-4o-mini"), ("groq", "groq/llama"))
    ]
    monkeypatch.setattr(
        agent_mod,
        "byok_catalog_for_user",
        lambda *_args, **_kwargs: ModelCatalogResponse(providers=[], models=listed),
    )

    def route(pick: str) -> ModelConfig:
        """Route a pick for alice, on a key or on credit."""
        store = SimpleNamespace(engine=world.engine)
        return model_router.route_local_byok_model(pick, job_store=store, username="alice") or ModelConfig(name=pick)

    async def turn_config(model: str | None, _effort: str | None, _fast: bool) -> ModelConfig:
        """Route a subagent's pick."""
        return route(str(model))

    parent = route(_PICK)
    catalog = await agent_mod._subagent_catalog(parent, world.engine, "alice")
    assert list(catalog.efforts) == ["openai/gpt-4o", "openai::openai/gpt-4o-mini"]
    child = await agent_mod._subagent_config(turn_config, parent, parent, catalog, "openai::openai/gpt-4o-mini", None)
    assert (child.name, child.token_source, child.extra["api_key"]) == ("openai/gpt-4o-mini", TOKEN_SOURCE_BYOK, _KEY)
    # The route checks the payer also for a model that a catalogue lists by mistake.
    others = ("openrouter/acme/small", "groq::groq/llama")
    wrong = SubagentCatalog(dict.fromkeys((parent.name, *others), ()), parent.name)
    for other in others:
        with pytest.raises(SubagentPickError, match="bills another way"):
            await agent_mod._subagent_config(turn_config, parent, parent, wrong, other, None)
    # A turn on credit keeps the hosted list, and a key's model cannot join it.
    managed = ModelConfig(name="openrouter/acme/small", token_source=TOKEN_SOURCE_MANAGED)
    assert list((await agent_mod._subagent_catalog(managed, world.engine, "alice")).efforts) == [
        "openrouter/acme/small"
    ]
    with pytest.raises(SubagentPickError, match="bills another way"):
        await agent_mod._subagent_config(turn_config, managed, managed, wrong, "groq::groq/llama", None)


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
