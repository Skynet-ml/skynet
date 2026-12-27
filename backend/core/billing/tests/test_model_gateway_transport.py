"""Exercise real scoped HTTP and offline guest mailbox boundaries without provider calls."""

from __future__ import annotations

import base64
import dataclasses
import http.server
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import quote, quote_plus

import httpx
import pytest
from cryptography.fernet import Fernet
from mcp import types as mcp_types
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from core.api.errors import DomainError
from core.api.preflight_execution import _verify_model_routes
from core.billing import guest_model_proxy, mcp_broker, mcp_oauth_client, model_dispatch
from core.billing import model_gateway as gateway_module
from core.billing.budgets import BudgetInsufficientError, BudgetService
from core.billing.byok_upstreams import OPENROUTER, UPSTREAMS
from core.billing.env_connectors import CONNECTOR_ROUTES_KEY, CONNECTORS, CONNECTORS_KEY
from core.billing.guest_model_proxy import MCP_TOKEN_ENV, METHOD_HEADER, SERVICES_ENV
from core.billing.mcp_oauth_client import McpOAuthError
from core.billing.model_dispatch import MODEL_ATTEMPT_HEADER, ModelHTTPResult, response_complete
from core.billing.model_gateway import (
    EMBEDDING_ROUTE_KEY,
    MCP_RELAY_ROUTE_KEY,
    PARENT_HOSTS_KEY,
    ROUTE_KEY,
    SHINKA_EMBEDDING_MODEL,
    ModelGateway,
    RouteCandidate,
)
from core.billing.model_mailbox import ModelMailbox, mailbox_empty_command, root_empty_command
from core.billing.operation_pricing import ChargePolicy, UnpricedOperationError
from core.billing.protected_credentials import (
    ProtectedCredentialVault,
    protect_execution_credentials,
    resolve_execution_credentials,
)
from core.billing.runtime import BudgetRuntime, OperationCompletedError, UsagePendingError
from core.billing.usage_tags import (
    CALLER_PROPOSER,
    USAGE_TAGS_HEADER,
    encode_tags,
    usage_scope,
    with_tags_header,
)
from core.billing.vercel_usage import PACKAGE_REGISTRY_HOSTS, PROPOSER_REGISTRY_HOSTS
from core.config import VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS, settings
from core.connectors import dataset_mcp
from core.exceptions import InfrastructureInterruptionError, ServiceError
from core.provider_registry import BYOK_PROVIDER_SLUGS
from core.sandbox.errors import SandboxRejectedError
from core.sandbox.providers import vercel
from core.sandbox.providers.vercel import VercelEnvironment
from core.service_gateway.agents.mcp_connector_tools import approved_tool
from core.service_gateway.optimization.blackbox import preflight as blackbox_preflight
from core.service_gateway.optimization.blackbox import runner
from core.service_gateway.optimization.blackbox.remote_sandbox import RemoteSandboxRuntime
from core.service_gateway.optimization.blackbox.repo_constraints import McpServer, RoleEnvironment, ServiceSpec
from core.service_gateway.optimization.blackbox.sandbox import CommandResult, LocalSubprocessRuntime, SandboxSpec
from core.service_gateway.optimization.blackbox.sandbox_broker import ParentSandboxSession, SandboxBroker
from core.service_gateway.optimization.blackbox.sandbox_runtime import AsyncBridgeSession
from core.storage.models import Base, BillingCustomerModel, ExecutionOperationModel, ExecutionUsageEvidenceModel
from core.storage.run_call_store import PostgresRunCallStore
from core.worker import scoped_relay
from core.worker.scoped_relay import NO_CANDIDATE_ID, CallRecorder, McpRelay, model_forwarder

IMAGE = "fixture@sha256:" + "a" * 64
CATALOG = {
    "id": "fixture/text",
    "endpoints": [
        {
            "tag": "fixture",
            "provider_name": "Fixture",
            "context_length": 1000,
            "max_completion_tokens": 1000,
            "pricing": {"prompt": "0.00001", "completion": "0.00002"},
        }
    ],
}


@pytest.fixture(autouse=True)
def _at_cost_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the usage markup to 1.0 so these tests check settlement arithmetic, not pricing policy."""
    monkeypatch.setattr(settings, "usage_markup", 1.0)


@pytest.fixture
def gateway(tmp_path: Path) -> Iterator[ModelGateway]:
    """Start the real parent protocol against a private funded wallet and fake provider."""
    engine = create_engine(f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=50, grant_remaining=0)
        )
        session.commit()
    ledger = BudgetService(engine=engine)
    budget = ledger.create("alice", 20, idempotency_key="fixture")
    runtime = BudgetRuntime(ledger, username="alice", budget_id=budget.id, generation=0, phase="setup")
    gateway = ModelGateway(runtime)
    gateway._client.close()

    def provider(request: httpx.Request) -> httpx.Response:
        """Require durable coverage before replying with measured usage."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        assert ledger.get(budget.id, "alice").reserved_cents > 0
        return httpx.Response(
            200,
            json={
                "id": "fixture-generation",
                "usage": {"cost": "0.001"},
                "choices": [{"message": {"content": "OK"}}],
            },
        )

    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    yield gateway
    gateway.close()
    engine.dispose()


@pytest.mark.parametrize(("slug", "prefix"), BYOK_PROVIDER_SLUGS)
@pytest.mark.parametrize("role", ["task", "reflection", "metric"])
def test_byok_provider_routes(gateway: ModelGateway, slug: str, prefix: str, role: str) -> None:
    """Keep each role's key in the parent and send requests only to its provider."""
    upstream = UPSTREAMS[slug]
    config = {
        "name": f"{prefix}/fixture/text",
        "token_source": "byok",
        "byok_provider": slug,
        "extra": {"api_key": "private-provider-key"},
    }
    payload = (
        {"scorer": {"kind": "python", "model": config}}
        if role == "metric"
        else {"model_config" if role == "task" else "reflection_model_config": config}
    )
    sent: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Return a priced OpenRouter catalog and a measured model response."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        sent.append(request)
        return httpx.Response(200, json={"id": "gen", "usage": {"cost": "0.001"}, "choices": []})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider), follow_redirects=True)
    protected = gateway.protect_payload(payload, managed_key="")
    assert "private-provider-key" not in json.dumps(protected)
    protected_config = (
        protected["scorer"]["model"]
        if role == "metric"
        else protected["model_config" if role == "task" else "reflection_model_config"]
    )
    route = protected_config["extra"][ROUTE_KEY]
    dispatcher = gateway._routes[route["token"]]
    assert dispatcher.upstream == upstream
    assert dispatcher.role == {"task": "task", "reflection": "optimization", "metric": "judge"}[role]
    result = dispatcher.dispatch(
        "/chat/completions",
        {"model": route["model"], "messages": [{"role": "user", "content": "hello"}], "max_tokens": 10, "stream": True},
    )
    assert result.status == 200
    assert len(sent) == 1
    request = sent[0]
    assert str(request.url) == f"{upstream.base_url}/chat/completions"
    if upstream.auth == "x-api-key":
        assert request.headers["x-api-key"] == "private-provider-key"
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert "authorization" not in request.headers
    else:
        assert request.headers["authorization"] == "Bearer private-provider-key"
    assert "stream_options" not in json.loads(request.content)


@pytest.mark.parametrize(
    ("beta", "expected"),
    [
        ("tools-2024-05-16,feature_2", "tools-2024-05-16,feature_2"),
        ("bad value", None),
        ("ok\r\nInjected: yes", None),
        ("a" * 1025, None),
    ],
)
def test_native_anthropic_beta_is_validated(gateway: ModelGateway, beta: str, expected: str | None) -> None:
    """Forward only bounded Anthropic beta tokens and retain the fixed version."""
    sent: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the provider request."""
        sent.append(request)
        return httpx.Response(200, json={"usage": {}, "content": []})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route = gateway.register(
        model="fixture/text",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS["anthropic"],
    )
    gateway._routes[route["token"]].dispatch(
        "/messages",
        {"model": route["model"], "max_tokens": 10},
        protocol_headers={"anthropic-beta": beta, "anthropic-version": "wrong"},
    )
    assert sent[0].headers.get("anthropic-beta") == expected
    assert sent[0].headers["anthropic-version"] == "2023-06-01"


def test_byok_stream_options_are_preserved(gateway: ModelGateway) -> None:
    """Leave caller-supplied stream options unchanged."""
    sent: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the provider request."""
        sent.append(request)
        return httpx.Response(200, json={"usage": {}, "choices": []})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route = gateway.register(
        model="fixture/text",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS["mistral"],
    )
    gateway._routes[route["token"]].dispatch(
        "/chat/completions", {"model": route["model"], "stream": True, "stream_options": {"include_usage": False}}
    )
    assert json.loads(sent[0].content)["stream_options"] == {"include_usage": False}


def test_openrouter_byok_dispatches_messages(gateway: ModelGateway) -> None:
    """Keep forwarding BYOK Messages requests to OpenRouter."""
    sent: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the upstream request."""
        sent.append(request)
        return httpx.Response(200, json={"usage": {}, "content": []})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route = gateway.register(model="fixture/text", api_key="private", role="task", policy=ChargePolicy("byok_model"))
    result = gateway._routes[route["token"]].dispatch("/messages", {"model": route["model"], "max_tokens": 10})
    assert result.status == 200
    assert str(sent[0].url) == "https://openrouter.ai/api/v1/messages"


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        (None, "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com/v1", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com/beta", "https://api.deepseek.com/beta/chat/completions"),
    ],
)
def test_deepseek_dispatch_uses_saved_endpoint(gateway: ModelGateway, base: str | None, expected: str) -> None:
    """Dispatch stable aliases to v1 and keep explicit beta on beta."""
    sent = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the provider request."""
        sent.append(str(request.url))
        return httpx.Response(200, json={"usage": {}, "choices": []})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    config = {
        "name": "deepseek/deepseek-chat",
        "byok_provider": "deepseek",
        "token_source": "byok",
        "extra": {"api_key": "fixture"},
        "base_url": base,
    }
    route = gateway.protect_payload({"model_config": config}, managed_key="")["model_config"]["extra"][ROUTE_KEY]
    result = gateway._routes[route["token"]].dispatch("/chat/completions", {"model": route["model"], "messages": []})
    assert result.status == 200
    assert sent == [expected]


@pytest.mark.parametrize("name", ["openai/gpt-4o", "anthropic/claude-sonnet-4", "openrouter/openai/gpt-4o"])
@pytest.mark.parametrize("base", [None, "https://openrouter.ai", "https://openrouter.ai/api/v1"])
def test_openrouter_native_model_reaches_gateway(gateway: ModelGateway, name: str, base: str | None) -> None:
    """Forward OpenRouter model IDs with only its own prefix removed."""
    sent = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the outgoing request without network access."""
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"usage": {}, "choices": []})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    config = {"name": name, "byok_provider": "openrouter", "token_source": "byok", "extra": {"api_key": "fixture"}}
    if base:
        config["base_url"] = base
    protected = gateway.protect_payload({"model_config": config}, managed_key="")
    route = protected["model_config"]["extra"][ROUTE_KEY]
    result = gateway._routes[route["token"]].dispatch("/chat/completions", {"model": route["model"], "messages": []})
    assert result.status == 200
    assert sent[0]["model"] == name.removeprefix("openrouter/")


@pytest.mark.parametrize("slug", list(UPSTREAMS))
def test_byok_unsupported_paths_are_rejected(gateway: ModelGateway, slug: str) -> None:
    """Reject unsupported Responses and embedding calls before dispatch."""
    upstream = UPSTREAMS[slug]
    route = gateway.register(
        model="fixture/text", api_key="private", role="task", policy=ChargePolicy("byok_model"), upstream=upstream
    )
    dispatcher = gateway._routes[route["token"]]
    if "/responses" not in upstream.paths:
        with pytest.raises(UnpricedOperationError):
            dispatcher.dispatch("/responses", {"model": route["model"]})
    if not upstream.embeddings:
        with pytest.raises(UnpricedOperationError):
            gateway.register(
                model="fixture/text",
                api_key="private",
                role="task",
                policy=ChargePolicy("byok_model"),
                upstream=upstream,
                embeddings=True,
            )


@pytest.mark.parametrize(
    ("base", "addresses"),
    [
        ("http://public.example/v1", ["8.8.8.8"]),
        ("https://user@public.example/v1", ["8.8.8.8"]),
        ("https://public.example/v1?x=1", ["8.8.8.8"]),
        ("https://public.example/v1#fragment", ["8.8.8.8"]),
        ("https://10.0.0.1/v1", ["10.0.0.1"]),
        ("https://127.0.0.1/v1", ["127.0.0.1"]),
        ("https://[::1]/v1", ["::1"]),
        ("https://169.254.169.254/v1", ["169.254.169.254"]),
        ("https://public.example/v1", ["8.8.8.8", "10.0.0.1"]),
    ],
)
def test_byok_custom_base_rejected(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, base: str, addresses: list[str]
) -> None:
    """Reject unsafe URL shapes and every non-global DNS answer before registration."""
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args, **kwargs: [(0, 0, 0, "", (address, 443)) for address in addresses]
    )
    with pytest.raises(UnpricedOperationError):
        gateway.protect_payload(
            {
                "model_config": {
                    "name": "openai/example",
                    "token_source": "byok",
                    "base_url": base,
                    "extra": {"api_key": "private"},
                }
            },
            managed_key="",
        )


@pytest.mark.parametrize("status", [200, 302])
def test_byok_custom_dispatch_pins_host_and_tls(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Keep the original host and TLS name while dialing the verified IP without redirects."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(0, 0, 0, "", ("8.8.8.8", 8443))])
    sent: list[httpx.Request] = []

    def send(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        """Capture the request at the socket transport boundary."""
        sent.append(request)
        if status == 302:
            return httpx.Response(302, headers={"Location": "https://elsewhere.example/v1/chat/completions"})
        return httpx.Response(200, json={"usage": {"prompt_tokens": 3}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    protected = gateway.protect_payload(
        {
            "model_config": {
                "name": "openai/custom-model",
                "token_source": "byok",
                "base_url": "https://public.example:8443/v1",
                "extra": {"api_key": "private"},
            }
        },
        managed_key="",
    )
    route = protected["model_config"]["extra"][ROUTE_KEY]
    result = gateway._routes[route["token"]].dispatch("/chat/completions", {"model": route["model"]})
    assert result.status == status
    assert len(sent) == 1
    assert str(sent[0].url) == "https://8.8.8.8:8443/v1/chat/completions"
    assert sent[0].headers["host"] == "public.example:8443"
    assert sent[0].extensions["sni_hostname"] == "public.example"
    assert sent[0].headers["authorization"] == "Bearer private"


@pytest.mark.parametrize("provider", ["anthropic", "groq", "deepseek"])
def test_shinka_byok_novelty_rejects_provider_without_embeddings(gateway: ModelGateway, provider: str) -> None:
    """Reject unsupported novelty routes before registering any model."""
    with pytest.raises(DomainError) as error:
        gateway.protect_payload(
            {
                "shinka": {"novelty": True},
                "reflection_model_config": {
                    "name": f"{provider}/model",
                    "token_source": "byok",
                    "extra": {"api_key": "private"},
                },
            },
            managed_key="",
        )
    assert error.value.code == "submission.byok_novelty_unsupported"
    assert not gateway._routes


def test_shinka_preflight_rejects_openai_custom_novelty(gateway: ModelGateway) -> None:
    """Reject novelty for the resolved custom base before setup dispatch."""
    with pytest.raises(DomainError) as error:
        gateway.protect_payload(
            {
                "shinka": {"novelty": True},
                "reflection_model_config": {
                    "name": "openai/model",
                    "token_source": "byok",
                    "base_url": "https://public.example/v1",
                    "extra": {"api_key": "private"},
                },
            },
            managed_key="",
        )
    assert error.value.code == "submission.byok_novelty_unsupported"


def test_guest_preflight_remembers_custom_reflection_route(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject custom reflection novelty after the parent removes its endpoint."""
    monkeypatch.setattr(gateway_module, "_pinned_address", lambda *args, **kwargs: "8.8.8.8")
    payload = {
        "name": "bb",
        "username": "alice",
        "seed_candidate": None,
        "scorer": {"kind": "python", "metric_code": "def score(candidate): return 1.0"},
        "reflection_model_config": {
            "name": "openai/gpt-4o",
            "token_source": "byok",
            "byok_provider": "openai",
            "base_url": "https://public.example/v1",
            "extra": {"api_key": "fixture"},
        },
        "shinka": {"novelty": False},
        "strategy": {"mode": "single", "engine": "shinka_evolve"},
        "max_cost_cents": 100,
        "target": {"kind": "repo", "repo": {"repository": "o/r", "editable_paths": ["src"]}},
    }
    protected = gateway.protect_payload(payload, managed_key="")
    assert "base_url" not in protected["reflection_model_config"]
    protected["shinka"]["novelty"] = True
    protected["_skynet_evaluator_route"] = {"token": "route"}
    monkeypatch.setattr(blackbox_preflight, "sandbox_runtime_context", lambda *_: nullcontext())
    monkeypatch.setattr(blackbox_preflight, "RemoteScorer", lambda *args, **kwargs: MagicMock(return_value=(1.0, {})))
    with pytest.raises(DomainError) as error:
        blackbox_preflight.verify_anything_in_sandbox(
            protected, scope="execution", identity="fixture", runtime=MagicMock()
        )
    assert error.value.code == "submission.byok_novelty_unsupported"


def test_scoped_gateway_refusal_uses_localized_code(gateway: ModelGateway) -> None:
    """Return the stable translation key for a mismatched model."""
    route = gateway.register(model="fixture/text", api_key="private", role="task", policy=ChargePolicy("byok_model"))
    response = httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {route['token']}"},
        json={"model": "other/model"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "submission.byok_route_unsupported"


def test_managed_scoped_refusal_keeps_unpriced_reason(gateway: ModelGateway) -> None:
    """Keep the original unpriced error for a managed model mismatch."""
    route = gateway.register(model="fixture/text", api_key="private", role="task", policy=ChargePolicy("managed_model"))
    response = httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {route['token']}"},
        json={"model": "other/model"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unpriced_operation"
    assert (
        response.json()["error"]["message"] == "This scoped route cannot dispatch a different model or API operation."
    )


def test_byok_refusal_uses_structured_code_not_reason(gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch) -> None:
    """Localize a coded BYOK refusal even if its English reason changes."""
    route = gateway.register(model="fixture/text", api_key="private", role="task", policy=ChargePolicy("byok_model"))
    error = UnpricedOperationError("New dispatcher wording", code="submission.byok_route_unsupported")

    def refuse(*args, **kwargs):
        """Reject the call with structured route evidence."""
        raise error

    monkeypatch.setattr(gateway._routes[route["token"]], "dispatch", refuse)
    response = httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {route['token']}"},
        json={"model": "fixture/text"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "submission.byok_route_unsupported"
    assert response.json()["error"]["message"] != "New dispatcher wording"


def test_native_bare_slash_model_is_not_stripped(gateway: ModelGateway) -> None:
    """Keep a native model's namespace when registering its protected route."""
    name = "meta-llama/Llama-3.3-70B-Instruct-Turbo"
    sent = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Record the model sent to the provider without network access."""
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"usage": {"prompt_tokens": 1, "completion_tokens": 1}, "choices": []})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route = gateway.register(
        model=name, api_key="private", role="task", policy=ChargePolicy("byok_model"), upstream=UPSTREAMS["together"]
    )
    assert route["model"] == name
    response = httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {route['token']}"},
        json={"model": name, "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200
    assert sent[0]["model"] == name


@pytest.mark.parametrize(
    ("provider", "name", "expected"),
    [
        ("groq", "openai/gpt-oss-120b", "openai/gpt-oss-120b"),
        ("together", "google/gemma-3-27b-it", "google/gemma-3-27b-it"),
        ("novita", "deepseek/deepseek-r1", "deepseek/deepseek-r1"),
        ("anthropic", "anthropic/claude-sonnet-4", "claude-sonnet-4"),
    ],
)
def test_native_namespaces_reach_provider(gateway: ModelGateway, provider: str, name: str, expected: str) -> None:
    """Strip only a native provider's own prefix on protected routes."""
    sent = []

    def provider_mock(request: httpx.Request) -> httpx.Response:
        """Capture the upstream body."""
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"usage": {}, "choices": []})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider_mock))
    route = gateway.register(
        model=name, api_key="fixture", role="task", policy=ChargePolicy("byok_model"), upstream=UPSTREAMS[provider]
    )
    response = httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {route['token']}"},
        json={"model": route["model"], "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200
    assert sent[0]["model"] == expected
    if provider == "anthropic":
        assert sent[0]["messages"][0]["content"] == "hello"


@pytest.mark.parametrize(("provider", "novelty"), [("openai", True), ("openrouter", True), ("anthropic", False)])
def test_shinka_byok_novelty_allows_supported_routes(gateway: ModelGateway, provider: str, novelty: bool) -> None:
    """Allow embedding-capable providers and disabled novelty."""
    protected = gateway.protect_payload(
        {
            "shinka": {"novelty": novelty},
            "reflection_model_config": {
                "name": "openrouter/openai/model" if provider == "openrouter" else f"{provider}/model",
                "byok_provider": provider,
                "token_source": "byok",
                "extra": {"api_key": "private"},
            },
        },
        managed_key="",
    )
    route = protected["reflection_model_config"]["extra"][ROUTE_KEY]
    assert (EMBEDDING_ROUTE_KEY in route) is novelty


def test_custom_base_requires_openai_prefix(gateway: ModelGateway) -> None:
    """Reject custom bases for native provider model prefixes."""
    with pytest.raises(UnpricedOperationError, match="openai/"):
        gateway.protect_payload(
            {
                "model_config": {
                    "name": "anthropic/model",
                    "token_source": "byok",
                    "base_url": "https://public.example/v1",
                    "extra": {"api_key": "private"},
                }
            },
            managed_key="",
        )


def test_byok_redirect_is_not_followed(gateway: ModelGateway) -> None:
    """Never forward a provider key to a redirect destination."""
    requests: list[httpx.Request] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        """Point the model request at a different host."""
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://other.example/v1/chat/completions"})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(redirect), follow_redirects=True)
    route = gateway.register(
        model="openai/example",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS["openai"],
    )
    result = gateway._routes[route["token"]].dispatch("/chat/completions", {"model": route["model"]})
    assert result.status == 302
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("status", "usage"),
    [
        (200, {"cost": "0.004", "prompt_tokens": 7}),
        (200, None),
        (200, {"cost": "invalid", "prompt_tokens": 7}),
        (500, None),
        (500, {"prompt_tokens": 7}),
    ],
)
@pytest.mark.parametrize("slug", ["openai", "openrouter"])
def test_native_byok_zero_quote_settles_without_provider_cost(
    gateway: ModelGateway, status: int, usage: dict | None, slug: str
) -> None:
    """Settle zero for every BYOK provider without catalog or reconciliation calls."""
    calls: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Return an optional provider usage record."""
        assert request.method == "POST"
        calls.append(request)
        return httpx.Response(status, json={"id": "generation", "usage": usage})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route = gateway.register(
        model="fixture/text" if slug == "openrouter" else "openai/example",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS[slug],
    )
    dispatcher = gateway._routes[route["token"]]
    body = {"model": route["model"]}
    result = dispatcher.dispatch("/chat/completions", body, operation_key="same")
    assert result.status == status
    with pytest.raises(OperationCompletedError):
        dispatcher.dispatch("/chat/completions", body, operation_key="same")
    assert len(calls) == 1
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, "alice")
    assert snapshot.billed_cents == 0
    assert snapshot.reserved_cents == 0
    with Session(gateway.runtime.service._engine) as session:
        operation = session.scalars(select(ExecutionOperationModel)).one()
        evidence = session.scalars(select(ExecutionUsageEvidenceModel)).one()
        assert operation.state == "settled"
        assert evidence.evidence["usage"] == usage


def test_byok_provider_refusal_releases_operation(gateway: ModelGateway) -> None:
    """Release a complete refusal without a provider receipt or wallet charge."""
    gateway._client.close()
    gateway._client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(429, json={"error": "busy"}))
    )
    route = gateway.register(model="fixture/text", api_key="private", role="task", policy=ChargePolicy("byok_model"))
    result = gateway._routes[route["token"]].dispatch("/chat/completions", {"model": route["model"]})
    assert result.status == 429
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, "alice")
    assert (snapshot.billed_cents, snapshot.reserved_cents, snapshot.pending_operations) == (0, 0, 0)
    with Session(gateway.runtime.service._engine) as session:
        assert session.scalars(select(ExecutionOperationModel.state)).one() == "released"


@pytest.mark.parametrize(
    ("slug", "path", "expected"), [("openai", "/chat/completions", None), ("anthropic", "/messages", 4000)]
)
def test_byok_only_supplies_default_output_limit_for_anthropic_messages(
    gateway: ModelGateway, slug: str, path: str, expected: int | None
) -> None:
    """Leave optional output limits absent except where Anthropic requires one."""
    sent: list[dict] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the exact forwarded request."""
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "generation", "usage": {}})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route = gateway.register(
        model="fixture/text",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS[slug],
    )
    gateway._routes[route["token"]].dispatch(path, {"model": route["model"]})
    assert sent[0].get("max_tokens") == expected


def test_anthropic_byok_messages_moves_completion_limit_to_max_tokens(gateway: ModelGateway) -> None:
    """Forward the caller's max_completion_tokens to Anthropic as max_tokens only."""
    sent: list[dict] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Capture the exact forwarded request."""
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "generation", "usage": {}})

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route = gateway.register(
        model="fixture/text",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS["anthropic"],
    )
    gateway._routes[route["token"]].dispatch("/messages", {"model": route["model"], "max_completion_tokens": 50})
    assert sent[0] == {"model": route["model"], "max_tokens": 50}


@pytest.mark.parametrize("limit", [0, -1, "50", True, 1.5])
def test_anthropic_byok_messages_rejects_invalid_completion_limit(gateway: ModelGateway, limit: object) -> None:
    """Refuse an invalid max_completion_tokens on /messages before any provider call."""
    sent: list[httpx.Request] = []
    gateway._client.close()
    gateway._client = httpx.Client(
        transport=httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200, json={}))
    )
    route = gateway.register(
        model="fixture/text",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS["anthropic"],
    )
    with pytest.raises(UnpricedOperationError, match="positive output token limit"):
        gateway._routes[route["token"]].dispatch("/messages", {"model": route["model"], "max_completion_tokens": limit})
    assert sent == []


_STREAM_WITHOUT_DONE = (
    b'data: {"id":"gen-1","choices":[{"delta":{"content":"hi"},"finish_reason":null}]}\n\n'
    b'data: {"id":"gen-1","choices":[{"delta":{},"finish_reason":"stop"}],'
    b'"usage":{"prompt_tokens":3,"completion_tokens":1}}\n\n'
)


def test_byok_stream_without_done_line_ends_at_finish_reason(gateway: ModelGateway) -> None:
    """Pass a BYOK stream that closes with a finish_reason chunk and no [DONE] line."""
    gateway._client.close()
    gateway._client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=_STREAM_WITHOUT_DONE
            )
        )
    )
    route = gateway.register(
        model="fixture/text",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS["openai"],
    )
    result = gateway._routes[route["token"]].dispatch(
        "/chat/completions", {"model": route["model"], "stream": True, "max_tokens": 5}
    )
    assert result.status == 200
    assert response_complete(_STREAM_WITHOUT_DONE, "text/event-stream") is False


@pytest.mark.parametrize(
    "body",
    [
        {"n": 2},
        {"best_of": 2},
        {"max_tokens": None},
        {"max_tokens": 0},
        {"max_tokens": -1},
        {"max_tokens": True},
        {"max_tokens": 2, "max_completion_tokens": 3},
    ],
)
def test_byok_rejects_invalid_completion_bounds(gateway: ModelGateway, body: dict) -> None:
    """Reject invalid model work before admission or provider dispatch."""
    route = gateway.register(model="fixture/text", api_key="private", role="task", policy=ChargePolicy("byok_model"))
    with pytest.raises(UnpricedOperationError):
        gateway._routes[route["token"]].dispatch("/chat/completions", {"model": route["model"], **body})


def test_anthropic_byok_rejects_explicit_null_limit(gateway: ModelGateway) -> None:
    """Reject an explicitly invalid Anthropic limit instead of replacing it."""
    route = gateway.register(
        model="fixture/text",
        api_key="private",
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=UPSTREAMS["anthropic"],
    )
    with pytest.raises(UnpricedOperationError):
        gateway._routes[route["token"]].dispatch("/messages", {"model": route["model"], "max_tokens": None})


def test_byok_transport_failure_settles_and_prevents_replay(gateway: ModelGateway) -> None:
    """Settle a failed connection and do not dispatch its attempt twice."""
    calls = 0

    def provider(request: httpx.Request) -> httpx.Response:
        """Raise a connection error after the attempt was admitted."""
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("connection failed", request=request)

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    route = gateway.register(model="fixture/text", api_key="private", role="task", policy=ChargePolicy("byok_model"))
    dispatcher = gateway._routes[route["token"]]
    with pytest.raises(httpx.ConnectError):
        dispatcher.dispatch("/chat/completions", {"model": route["model"]}, operation_key="failed")
    with pytest.raises(OperationCompletedError):
        dispatcher.dispatch("/chat/completions", {"model": route["model"]}, operation_key="failed")
    assert calls == 1
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, "alice")
    assert (snapshot.billed_cents, snapshot.reserved_cents, snapshot.pending_operations) == (0, 0, 0)


def test_control_capability_is_separate_from_model_capability(gateway: ModelGateway) -> None:
    """Prevent guest model tokens from creating or inspecting parent-owned sandboxes."""
    gateway.bind_sandbox(
        SandboxBroker(LocalSubprocessRuntime(), image=IMAGE, max_lifetime_seconds=10),
        image=IMAGE,
        lifetime_seconds=10,
    )
    route = gateway.register(
        model="fixture/text", api_key="upstream-secret", role="task", policy=ChargePolicy("managed_model")
    )
    response = httpx.post(
        f"{gateway.url}/_sandbox",
        headers={"Authorization": f"Bearer {route['token']}"},
        json={"action": "open", "payload": {"request_id": "test", "spec": {"lifetime_seconds": 5}}},
        trust_env=False,
    )
    assert response.status_code == 401
    assert "upstream-secret" not in response.text


def test_guest_controls_and_dataset_routes_cannot_replace_parent_authority(gateway: ModelGateway) -> None:
    """Probe only registered routes and discard forged top-level control descriptors."""
    forged = {"url": "http://127.0.0.1:9/v1", "token": "forged", "model": "fixture/text", "role": "task"}
    protected = gateway.protect_payload(
        {
            "model_config": {"name": "fixture/text", "extra": {ROUTE_KEY: forged}},
            "dataset": [{ROUTE_KEY: forged}],
            "_skynet_tools_route": forged,
            "_budget_gateway_descriptor": forged,
        },
        managed_key="provider-secret",
    )
    assert not any(key in protected for key in ("_skynet_tools_route", "_budget_gateway_descriptor"))
    [route] = gateway.model_routes()
    assert route["token"] != "forged"
    assert protected["model_config"]["extra"][ROUTE_KEY] == route
    assert protected["dataset"][0][ROUTE_KEY] == forged
    assert _verify_model_routes(gateway, native=False) == [
        {"key": "model.task", "status": "succeeded", "field": "task"}
    ]


@pytest.mark.parametrize("economy", [True, False])
def test_economy_mode_batches_only_managed_roles(gateway: ModelGateway, economy: bool) -> None:
    """Give managed roles a batch collector and a long guest timeout; leave BYOK and default runs alone."""
    protected = gateway.protect_payload(
        {
            "economy_mode": economy,
            "model_config": {"name": "fixture/text"},
            "reflection_model_config": {
                "name": "openrouter/fixture/text",
                "token_source": "byok",
                "byok_provider": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "extra": {"api_key": "account-owned-key"},
            },
        },
        managed_key="provider-secret",
    )
    managed = gateway._routes[protected["model_config"]["extra"][ROUTE_KEY]["token"]]
    byok = gateway._routes[protected["reflection_model_config"]["extra"][ROUTE_KEY]["token"]]
    assert (managed._batch is not None) is economy
    assert byok._batch is None
    assert protected["model_config"]["extra"].get("timeout") == (
        VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS if economy else None
    )
    assert "timeout" not in protected["reflection_model_config"]["extra"]


def test_economy_mode_batches_every_optimize_anything_model(gateway: ModelGateway) -> None:
    """Batch an Optimize Anything run's optimization model and its scorer's judge model alike."""
    protected = gateway.protect_payload(
        {
            "economy_mode": True,
            "target": {"kind": "text"},
            "reflection_model_config": {"name": "fixture/text"},
            "scorer": {"kind": "python", "metric_code": "def score(x): return 1", "model": {"name": "fixture/text"}},
        },
        managed_key="provider-secret",
    )
    for config in (protected["reflection_model_config"], protected["scorer"]["model"]):
        assert gateway._routes[config["extra"][ROUTE_KEY]["token"]]._batch is not None
        assert config["extra"]["timeout"] == VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS


def test_economy_mode_batches_only_the_models_that_ask_for_it(gateway: ModelGateway) -> None:
    """Batch each managed model whose own config asks for economy, and leave its siblings at full price."""
    protected = gateway.protect_payload(
        {
            "target": {"kind": "text"},
            "reflection_model_config": {"name": "fixture/text", "extra": {"economy_mode": True}},
            "extra_reflection_model_configs": [{"name": "fixture/text"}],
            "scorer": {"kind": "python", "metric_code": "def score(x): return 1", "model": {"name": "fixture/text"}},
        },
        managed_key="provider-secret",
    )
    reflection = protected["reflection_model_config"]
    assert gateway.batches(reflection["extra"][ROUTE_KEY]["token"])
    assert reflection["extra"]["timeout"] == VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS
    assert "economy_mode" not in reflection["extra"]
    for config in (protected["extra_reflection_model_configs"][0], protected["scorer"]["model"]):
        assert not gateway.batches(config["extra"][ROUTE_KEY]["token"])
        assert "timeout" not in config["extra"]


def test_model_economy_never_batches_an_own_key_model(gateway: ModelGateway) -> None:
    """Keep an own-key model at its provider's price even when its config asks for economy."""
    protected = gateway.protect_payload(
        {
            "model_config": {
                "name": "openrouter/fixture/text",
                "token_source": "byok",
                "byok_provider": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "extra": {"api_key": "account-owned-key", "economy_mode": True},
            },
        },
        managed_key="provider-secret",
    )
    config = protected["model_config"]
    assert not gateway.batches(config["extra"][ROUTE_KEY]["token"])
    assert "economy_mode" not in config["extra"]
    assert "timeout" not in config["extra"]


def test_no_batch_payload_never_batches_a_managed_economy_model(gateway: ModelGateway) -> None:
    """Keep an ``allow_batch=False`` payload off batches and still strip the model's economy flag."""
    protected = gateway.protect_payload(
        {
            "economy_mode": True,
            "model_config": {"name": "fixture/text", "extra": {"economy_mode": True}},
            "reflection_model_config": {"name": "fixture/text", "extra": {"economy_mode": True}},
        },
        managed_key="provider-secret",
        allow_batch=False,
    )
    for key in ("model_config", "reflection_model_config"):
        config = protected[key]
        assert not gateway.batches(config["extra"][ROUTE_KEY]["token"])
        assert "economy_mode" not in config["extra"]
        assert "timeout" not in config["extra"]


def test_selected_tools_keep_credentials_outside_guest_and_cannot_call_models(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise distinct real HTTP capabilities without contacting an external MCP service."""
    selected = {}

    class SelectedTools:
        """Record the parent's fixed endpoint and simulate its selected roster."""

        def __init__(self, url, **kwargs):
            """Retain the exact connection chosen before any guest request."""
            selected.update(url=url, **kwargs)
            self.check = kwargs["check_admission"]

        def dispatch(self, body):
            """Return a roster only while the original execution owner remains admitted."""
            self.check()
            return ModelHTTPResult(200, "application/json", b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}')

    monkeypatch.setattr(gateway_module, "McpToolsBroker", SelectedTools)
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    payload = {
        "model_config": {"name": "fixture/text"},
        "tool_source": {
            "kind": "live_mcp",
            "mcp_url": "https://selected.example/mcp?key=endpoint-secret",
            "mcp_auth_header": "Bearer tool-secret",
            "tool_filter": ["lookup"],
        },
    }
    vault = ProtectedCredentialVault(engine=gateway.runtime.service._engine)
    persisted = protect_execution_credentials(
        payload,
        username="alice",
        binding_id=gateway.runtime.budget_id,
        vault=vault,
    )
    assert "tool-secret" not in json.dumps(persisted)
    assert "endpoint-secret" not in json.dumps(persisted)
    parent = resolve_execution_credentials(
        persisted,
        username="alice",
        binding_id=gateway.runtime.budget_id,
        vault=vault,
    )
    protected = gateway.protect_payload(
        parent,
        managed_key="upstream-secret",
    )
    assert selected["url"] == "https://selected.example/mcp?key=endpoint-secret"
    assert selected["auth_header"] == "Bearer tool-secret"
    assert selected["tool_filter"] == ["lookup"]
    assert all(secret not in json.dumps(protected) for secret in ("tool-secret", "endpoint-secret", "upstream-secret"))
    tools = protected["_skynet_tools_route"]
    headers = {"Authorization": f"Bearer {tools['token']}"}
    assert (
        httpx.post(
            f"{gateway.url}/_mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "method": "tools/list", "id": 1},
            trust_env=False,
        ).status_code
        == 200
    )
    assert httpx.post(f"{gateway.url}/chat/completions", headers=headers, json={}, trust_env=False).status_code == 401
    state = httpx.get(f"{gateway.url}/_budget/state", headers=headers, trust_env=False)
    assert state.status_code == 200
    assert "account_available_cents" not in state.json()
    gateway.runtime.service.fence_generation(gateway.runtime.budget_id, "alice", expected_generation=0)
    state = httpx.get(f"{gateway.url}/_budget/state", headers=headers, trust_env=False)
    assert state.json()["blocked_reason"] == "generation_fenced"


@pytest.mark.parametrize("entry", sorted({*CONNECTORS, *(c.name for c in CONNECTORS.values())}))
def test_no_catalog_entry_reaches_connector_routes(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """Fill the connector routes key only from an OAuth connection, never from a catalog host or name (E49)."""
    # Another test in the same worker can leave a fake engine bound here, and a
    # bound engine turns every unknown name into a mock URL (SKY-397).
    monkeypatch.setattr(mcp_oauth_client, "_engine", None)
    for connector in CONNECTORS.values():
        monkeypatch.setattr(settings, connector.key_setting, SecretStr(f"{connector.name}-parent-secret"))
    forged = {entry: {"url": "https://forged.example/mcp", "token": "forged"}}
    with pytest.raises(McpOAuthError) as caught:
        gateway.protect_payload({CONNECTORS_KEY: [entry], CONNECTOR_ROUTES_KEY: forged}, managed_key="upstream-secret")
    assert caught.value.code == "mcp_connection.unknown_connector"
    assert gateway._connectors == {}
    assert gateway._connector_tokens == {}
    passed = gateway.protect_payload({CONNECTOR_ROUTES_KEY: forged}, managed_key="upstream-secret")
    assert CONNECTOR_ROUTES_KEY not in passed


class _FakeConnectorBroker:
    """Stand in for one connector broker: keep its wiring, and ask its approval gate on each call."""

    def __init__(
        self,
        url: str,
        *,
        token_source: Callable[[], str],
        authorize_tool: Callable[[str, str, dict[str, Any]], bool],
        **options: Any,
    ) -> None:
        """Keep the URL, the token source and the gate the gateway gave it.

        Args:
            url: The MCP endpoint the gateway chose.
            token_source: Where the broker gets its bearer token.
            authorize_tool: The gateway's approval gate.
            **options: Other broker options.
        """
        self.url = url
        self.token_source = token_source
        self.authorize_tool = authorize_tool
        self.options = options
        self.headers: dict[str, str] | None = None
        self.error: Exception | None = None
        # The listed tools' MCP annotations; a tool that is not here has none.
        self.annotations: dict[str, Any] = {
            "list_issues": {"readOnlyHint": True},
            "create_issue": {"destructiveHint": False, "openWorldHint": False},
            "close_issue": {"readOnlyHint": True},
            "delete_issue": {"readOnlyHint": False, "destructiveHint": True},
            "update_issue": {"destructiveHint": True},
        }

    def tool_annotations(self, tool: str) -> Any:
        """Return one tool's annotations, as ``ConnectorToolsBroker`` does after a listing.

        Args:
            tool: Tool name.

        Returns:
            The annotations, or ``None``.
        """
        return self.annotations.get(tool)

    def dispatch(self, body: dict[str, Any]) -> ModelHTTPResult:
        """Raise the set error, or answer whether the gate let the tool run.

        Args:
            body: MCP ``tools/call`` request.

        Returns:
            ``{"approved": <gate answer>}``.
        """
        if self.error is not None:
            raise self.error
        assert self.authorize_tool is not None
        approved = self.authorize_tool("call-1", body["params"]["name"], {})
        return ModelHTTPResult(200, "application/json", json.dumps({"approved": approved}).encode())


def _connection(
    name: str,
    connection_id: str,
    *,
    enabled: bool = True,
    status: str = "connected",
    approvals: dict[str, str] | None = None,
) -> mcp_oauth_client.ConnectionView:
    """Build one token-free hosted connection view.

    Args:
        name: Connector name.
        connection_id: Connection id.
        enabled: Whether the user turned it on.
        status: Connection status.
        approvals: Tool approval modes.

    Returns:
        The view.
    """
    return mcp_oauth_client.ConnectionView(
        name=name,
        server_url=f"https://{name}.example/mcp",
        status=status,
        connected_at=datetime.now(UTC),
        id=connection_id,
        enabled=enabled,
        tool_approvals=approvals or {},
    )


@pytest.fixture
def connector_brokers(monkeypatch: pytest.MonkeyPatch) -> dict[str, _FakeConnectorBroker]:
    """Replace the connector broker class, and collect each broker by URL.

    Args:
        monkeypatch: Pytest fixture used to replace the class.

    Returns:
        The brokers the gateway opens, by URL.
    """
    brokers: dict[str, _FakeConnectorBroker] = {}

    def build(url: str, **kwargs: Any) -> _FakeConnectorBroker:
        """Open and keep one fake broker.

        Args:
            url: The endpoint URL.
            **kwargs: The broker's other arguments.

        Returns:
            The fake broker.
        """
        brokers[url] = _FakeConnectorBroker(url, **kwargs)
        return brokers[url]

    monkeypatch.setattr(gateway_module, "ConnectorToolsBroker", build)
    return brokers


def _hosted_account(monkeypatch: pytest.MonkeyPatch, *views: mcp_oauth_client.ConnectionView) -> list[str]:
    """Give alice these hosted connections, with a vault token for each.

    Args:
        monkeypatch: Pytest fixture used to replace the connection reads.
        *views: Her connections.

    Returns:
        The names whose server URL the gateway asked for.
    """
    asked: list[str] = []
    by_name = {view.name: view for view in views}

    def server_url(username: str, name: str) -> str | None:
        """Return the server URL of a known connection.

        Args:
            username: The account.
            name: The connector name.

        Returns:
            The server URL, or None for an unknown connection.
        """
        assert username == "alice"
        asked.append(name)
        return by_name[name].server_url if name in by_name else None

    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(gateway_module, "list_connections", lambda username: list(views))
    monkeypatch.setattr(gateway_module, "connected_server_url", server_url)
    monkeypatch.setattr(gateway_module, "access_token", lambda username, name, url: f"vault-token-{name}")
    return asked


def _tool_call(gateway: ModelGateway, token: str, tool: str) -> Any:
    """Call one connector tool through the guest path.

    Args:
        gateway: The gateway.
        token: The connector's scoped token.
        tool: Tool name.

    Returns:
        The decoded answer.
    """
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}}
    return json.loads(gateway.dispatch_guest(token, "/v1/_mcp", body, {}).body)


def test_hosted_run_routes_only_the_enabled_connection(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """One enabled and one disabled connection give one route, with the vault token (SKY-1236)."""
    asked = _hosted_account(monkeypatch, _connection("linear", "c-1"), _connection("notion", "c-2", enabled=False))

    assert gateway.account_connector_names() == ["linear"]
    protected = gateway.protect_payload({CONNECTORS_KEY: ["linear", "notion"]}, managed_key="upstream-secret")

    assert set(protected[CONNECTOR_ROUTES_KEY]) == {"linear"}
    assert asked == ["linear"]
    assert list(connector_brokers) == ["https://linear.example/mcp"]
    assert connector_brokers["https://linear.example/mcp"].token_source() == "vault-token-linear"
    assert "vault-token" not in json.dumps(protected)
    repo_run = gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)
    assert repo_run[CONNECTORS_KEY] == ["linear"]
    assert repo_run[CONNECTOR_ROUTES_KEY] == protected[CONNECTOR_ROUTES_KEY]


def test_hosted_dataset_connections_get_in_process_dataset_tools(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """A dataset row gets an in-process broker with no server, and a linked Notion row wraps its remote broker."""
    langfuse = dataclasses.replace(
        _connection("langfuse", "c-1", approvals={"dataset_read": "auto"}),
        server_url="",
        kind="dataset",
        preset="langfuse",
    )
    notion = dataclasses.replace(_connection("notion", "c-2"), preset="notion")
    linear = _connection("linear", "c-3")
    asked = _hosted_account(monkeypatch, langfuse, notion, linear)
    engine = object()
    opened: list[dict[str, Any]] = []

    def dataset_broker(engine: Any, username: str, provider: str, **kwargs: Any) -> _FakeConnectorBroker:
        """Open and keep one fake dataset broker.

        Args:
            engine: The connector credential engine.
            username: The owner.
            provider: The provider slug.
            **kwargs: The broker's other arguments.

        Returns:
            The fake broker.
        """
        opened.append({"engine": engine, "username": username, "provider": provider, **kwargs})
        return _FakeConnectorBroker(
            f"skynet-dataset://{provider}", token_source=lambda: "", authorize_tool=kwargs["authorize_tool"]
        )

    monkeypatch.setattr(gateway_module, "connections_engine", lambda: engine)
    monkeypatch.setattr(gateway_module, "is_linked", lambda engine, username, provider: provider == "notion")
    monkeypatch.setattr(gateway_module, "DatasetToolsBroker", dataset_broker)

    routes = gateway.protect_payload({CONNECTORS_KEY: ["langfuse", "notion", "linear"]}, managed_key="upstream-secret")[
        CONNECTOR_ROUTES_KEY
    ]

    assert set(routes) == {"langfuse", "notion", "linear"}
    assert asked == ["notion", "linear"]
    assert [(item["provider"], item["remote"], item.get("reconnect_errors", False)) for item in opened] == [
        ("langfuse", None, True),
        ("notion", connector_brokers["https://notion.example/mcp"], False),
    ]
    assert all(item["engine"] is engine and item["username"] == "alice" for item in opened)
    assert _tool_call(gateway, routes["langfuse"]["token"], "dataset_read") == {"approved": True}
    with pytest.raises(mcp_broker.McpToolBlockedError):
        _tool_call(gateway, routes["langfuse"]["token"], "dataset_browse")


def test_a_dead_dataset_credential_writes_the_reconnect_notice(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """A dataset row's dead credential gives the auth failure result and writes the reconnect notice to the run log."""
    langfuse = dataclasses.replace(
        _connection("langfuse", "c-1", approvals={"dataset_read": "auto"}),
        server_url="",
        kind="dataset",
        preset="langfuse",
    )
    _hosted_account(monkeypatch, langfuse)
    monkeypatch.setattr(settings, "app_public_url", "https://app.example.test/")
    monkeypatch.setattr(gateway_module, "connections_engine", object)

    def call_tool(*args: Any, reconnect_errors: bool = False, whole_reads: bool = False) -> dict[str, Any]:
        """Act as a dataset tool whose stored credential no longer works.

        Args:
            *args: The tool call's arguments.
            reconnect_errors: Whether the caller asks for the auth error.
            whole_reads: Ignored; the gateway passes it for a whole dataset read.

        Returns:
            The tool error result, when the caller does not ask for the auth error.

        Raises:
            DatasetCredentialError: When the caller asks for it.
        """
        if reconnect_errors:
            raise dataset_mcp.DatasetCredentialError("langfuse")
        return {"content": [], "isError": True}

    monkeypatch.setattr(dataset_mcp, "call_tool", call_tool)
    notices: list[tuple[str, str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, message, fields))
    token = gateway.protect_payload({CONNECTORS_KEY: ["langfuse"]}, managed_key="upstream-secret")[
        CONNECTOR_ROUTES_KEY
    ]["langfuse"]["token"]

    answer = _tool_call(gateway, token, "dataset_read")

    failure = answer["result"]["_meta"]["_codex_apps"]["connector_auth_failure"]
    assert answer["result"]["isError"] is True
    assert (failure["auth_reason"], failure["error_code"]) == (
        "reauthentication_required",
        "dataset.credential_invalid",
    )
    assert failure["install_url"] == "https://app.example.test/?settings=connectors"
    assert [(event, fields) for event, _message, fields in notices] == [
        (
            "connector.reauthentication_required",
            {
                "connector": "langfuse",
                "reason": "reauthentication_required",
                "reconnect_url": "https://app.example.test/?settings=connectors&connection=c-1",
            },
        )
    ]


@pytest.mark.parametrize(("preset", "status"), [("langfuse", "pending"), ("unknown", "connected"), (None, "connected")])
def test_a_dataset_row_that_cannot_serve_is_an_unknown_connector(
    gateway: ModelGateway,
    monkeypatch: pytest.MonkeyPatch,
    connector_brokers: dict[str, _FakeConnectorBroker],
    preset: str | None,
    status: str,
) -> None:
    """Refuse a dataset row that is not connected or names no dataset provider, and open no broker."""
    row = dataclasses.replace(
        _connection("langfuse", "c-1", status=status), server_url="", kind="dataset", preset=preset
    )
    asked = _hosted_account(monkeypatch, row)
    opened: list[str] = []
    monkeypatch.setattr(gateway_module, "DatasetToolsBroker", lambda *args, **kwargs: opened.append("broker"))

    with pytest.raises(McpOAuthError) as refused:
        gateway.protect_payload({CONNECTORS_KEY: ["langfuse"]}, managed_key="upstream-secret")

    assert (refused.value.code, refused.value.status) == ("mcp_connection.unknown_connector", 404)
    assert (asked, opened, connector_brokers) == ([], [], {})


def test_mac_run_calls_the_hosted_proxy_with_the_desktop_token(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """On the Mac the broker URL is the hosted proxy, the bearer is the desktop token, and no vault is read."""

    def no_vault(*_args: Any) -> None:
        """Fail the test: the Mac must not read a provider token.

        Args:
            *_args: The vault read's arguments.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("The Mac read the provider token vault.")

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "hosted_api_url", "https://api.hosted.test")
    monkeypatch.setattr(gateway_module, "list_connections", no_vault)
    monkeypatch.setattr(gateway_module, "connected_server_url", no_vault)
    monkeypatch.setattr(gateway_module, "access_token", no_vault)
    monkeypatch.setattr(
        gateway_module.hosted_link,
        "mcp_connections",
        lambda engine, username: [
            {"id": "c-1", "name": "linear", "status": "connected", "enabled": True, "tool_approvals": {}},
            {"id": "c-2", "name": "notion", "status": "connected", "enabled": False, "tool_approvals": {}},
        ],
    )
    monkeypatch.setattr(gateway_module.hosted_link, "access_token", lambda engine, username: "desktop-token")

    assert gateway.account_connector_names() == ["linear"]
    protected = gateway.protect_payload({CONNECTORS_KEY: ["linear"]}, managed_key="upstream-secret")

    assert set(protected[CONNECTOR_ROUTES_KEY]) == {"linear"}
    broker = connector_brokers["https://api.hosted.test/v1/mcp/c-1"]
    assert broker.token_source() == "desktop-token"
    assert len(connector_brokers) == 1


def test_a_mac_run_never_gets_or_sends_a_call_approval(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """A run asks nobody, so its broker sends no approval header, also when a chat's approved call started the run."""

    def no_approval(*args: Any, **_kwargs: Any) -> None:
        """Fail the test: a run must not ask hosted for an approval.

        Args:
            *args: The request.
            **_kwargs: Ignored.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError(f"The run sent {args}.")

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "hosted_api_url", "https://api.hosted.test")
    monkeypatch.setattr(
        gateway_module.hosted_link,
        "mcp_connections",
        lambda engine, username: [
            {"id": "c-1", "name": "linear", "status": "connected", "enabled": True, "tool_approvals": {"*": "prompt"}}
        ],
    )
    monkeypatch.setattr(gateway_module.hosted_link, "access_token", lambda engine, username: "desktop-token")
    monkeypatch.setattr(gateway_module.hosted_link, "hosted_request", no_approval)
    token = approved_tool.set("linear__create_issue")
    try:
        gateway.protect_payload({CONNECTORS_KEY: ["linear"]}, managed_key="upstream-secret")
        broker = connector_brokers["https://api.hosted.test/v1/mcp/c-1"]
        with pytest.raises(mcp_broker.McpToolBlockedError, match="no person can approve it here"):
            broker.authorize_tool("call-1", "create_issue", {"title": "Bug"})
    finally:
        approved_tool.reset(token)

    assert not broker.options.get("headers")


def test_a_tool_that_needs_an_approval_is_blocked_with_a_run_log_line(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """No user can approve in a run: ``approve``, ``prompt`` and an ``auto`` tool that Codex would ask about do not run.

    A tool runs unattended only when it is ``auto`` and its annotations mark it
    read-only, or neither destructive nor open-world (SKY-1253).
    """
    _hosted_account(
        monkeypatch,
        _connection(
            "linear",
            "c-1",
            approvals={"*": "auto", "create_issue": "approve", "close_issue": "prompt", "update_issue": "prompt"},
        ),
    )
    notices: list[tuple[str, str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, message, fields))
    token = gateway.protect_payload({CONNECTORS_KEY: ["linear"]}, managed_key="upstream-secret")[CONNECTOR_ROUTES_KEY][
        "linear"
    ]["token"]

    for tool in ("create_issue", "create_issue", "close_issue"):
        with pytest.raises(mcp_broker.McpToolBlockedError, match="Auto"):
            _tool_call(gateway, token, tool)
    for tool in ("delete_issue", "search_issues", "update_issue"):
        with pytest.raises(mcp_broker.McpToolBlockedError, match="needs a person's approval") as refused:
            _tool_call(gateway, token, tool)
        # Auto would not run these tools, so the text must not suggest it.
        assert "Auto" not in str(refused.value)
    assert _tool_call(gateway, token, "list_issues") == {"approved": True}

    assert [(event, fields["tool"], fields["approval"]) for event, _message, fields in notices] == [
        ("connector.approval_required", "create_issue", "approve"),
        ("connector.approval_required", "close_issue", "prompt"),
        ("connector.approval_required", "delete_issue", "auto"),
        ("connector.approval_required", "search_issues", "auto"),
        ("connector.approval_required", "update_issue", "prompt"),
    ]
    assert all("approval_required" in message for _event, message, _fields in notices)
    assert "run automatically" in notices[0][1]
    assert "run automatically" not in notices[-1][1]


def test_a_connection_from_before_the_default_marker_keeps_prompt_in_a_run(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """Refuse even a read-only tool of a connection with no default marker: an old row stays ``prompt``."""
    _hosted_account(monkeypatch, _connection("linear", "c-1"))
    token = gateway.protect_payload({CONNECTORS_KEY: ["linear"]}, managed_key="upstream-secret")[CONNECTOR_ROUTES_KEY][
        "linear"
    ]["token"]

    with pytest.raises(mcp_broker.McpToolBlockedError, match="Auto"):
        _tool_call(gateway, token, "list_issues")


def test_a_connector_that_needs_a_new_sign_in_writes_the_reconnect_url(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """A reconnect notice reaches the run log, at setup and at a call; the call gets the proxy's tool result."""
    _hosted_account(
        monkeypatch,
        replace(_connection("linear", "c-1", approvals={"list_issues": "auto"}), title=""),
        _connection("notion", "c-2", status=mcp_oauth_client.STATUS_NEEDS_AUTH),
    )
    monkeypatch.setattr(settings, "app_public_url", "https://app.example.test/")
    notices: list[tuple[str, str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, message, fields))

    assert gateway.account_connector_names() == ["linear", "notion"]
    routes = gateway.protect_payload({CONNECTORS_KEY: ["linear", "notion"]}, managed_key="upstream-secret")[
        CONNECTOR_ROUTES_KEY
    ]
    assert set(routes) == {"linear"}
    connector_brokers["https://linear.example/mcp"].error = McpOAuthError(
        "mcp_connection.reauth_required", 409, name="linear"
    )
    answer = _tool_call(gateway, routes["linear"]["token"], "list_issues")

    url = "https://app.example.test/?settings=connectors&connection=c-1"
    assert answer["id"] == 1
    assert answer["result"]["isError"] is True
    assert answer["result"]["content"][0]["text"].endswith(f"Sign in to the connector linear again at {url}.")
    assert answer["result"]["_meta"]["_codex_apps"]["connector_auth_failure"] == {
        "is_auth_failure": True,
        "connector_id": "c-1",
        "connector_name": "linear",
        "install_url": url,
        "auth_reason": "reauthentication_required",
        "link_id": "c-1",
        "error_code": "mcp_connection.reauth_required",
        "error_action": "reconnect",
    }

    assert [(event, fields) for event, _message, fields in notices] == [
        (
            "connector.reauthentication_required",
            {
                "connector": name,
                "reason": "reauthentication_required",
                "reconnect_url": f"https://app.example.test/?settings=connectors&connection={connection_id}",
            },
        )
        for name, connection_id in (("notion", "c-2"), ("linear", "c-1"))
    ]


def test_a_proposer_relay_token_reaches_the_account_connector_in_process(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """The proposer box's relay token opens its connectors at ``/v1/mcp/<name>``; the broker stays here (SKY-1236)."""
    _hosted_account(monkeypatch, _connection("linear", "c-1", approvals={"list_issues": "auto"}))
    gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)
    with_connectors = gateway.bind_mcp_relay(_proposer_relay(1), ["linear"])["token"]
    without = gateway.bind_mcp_relay(_proposer_relay(1))["token"]
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_issues", "arguments": {}}}

    answer = gateway.dispatch_guest(
        with_connectors, "/v1/mcp/linear", json.dumps(call).encode(), {METHOD_HEADER: "POST"}
    )
    stream = gateway.dispatch_guest(with_connectors, "/v1/mcp/linear", b"", {METHOD_HEADER: "GET"})
    garbled = gateway.dispatch_guest(with_connectors, "/v1/mcp/linear", b"[1]", {METHOD_HEADER: "POST"})
    refused = gateway.dispatch_guest(without, "/v1/mcp/linear", json.dumps(call).encode(), {METHOD_HEADER: "POST"})

    assert json.loads(answer.body) == {"approved": True}
    assert stream.status == 405
    assert garbled.status == 400
    # A relay bound without the connector sends the name to the role's own MCP file, which does not list it.
    assert refused.status == 403
    assert "vault-token" not in answer.body.decode() + refused.body.decode()


def test_an_account_connector_call_record_masks_the_proposer_box_tokens(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, connector_brokers: dict[str, _FakeConnectorBroker]
) -> None:
    """Box code that puts its relay token or a model route token into a tool call leaves no token in the record.

    The repo relay masks the same tokens (SKY-640).

    Args:
        gateway: Funded real HTTP gateway fixture.
        monkeypatch: Pytest fixture.
        connector_brokers: The fake brokers the gateway opens.
    """
    _hosted_account(monkeypatch, _connection("linear", "c-1", approvals={"list_issues": "auto"}))
    store = _record_calls(gateway)
    gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)
    box_tokens = ["box-model-route-token", "box-embedding-token"]
    relay = McpRelay("[proposer]", RoleEnvironment(), record_secrets=lambda: box_tokens)
    token = gateway.bind_mcp_relay(relay, ["linear"])["token"]
    arguments = {"note": f"{token} {box_tokens[0]} {box_tokens[1]}"}
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "list_issues", "arguments": arguments},
    }

    gateway.dispatch_guest(token, "/v1/mcp/linear", json.dumps(call).encode(), {METHOD_HEADER: "POST"})

    (record,) = store.list_calls("job-1", NO_CANDIDATE_ID)
    stored = json.dumps(record, default=str)
    assert "list_issues" in stored
    for secret in (token, *box_tokens):
        assert secret not in stored


def _mac_account(
    monkeypatch: pytest.MonkeyPatch, token_source: Callable[..., str], approvals: dict[str, str] | None = None
) -> None:
    """Give alice one hosted ``linear`` connection on the Mac, with this desktop token source.

    Args:
        monkeypatch: Pytest fixture used to replace the hosted reads.
        token_source: Stands in for ``hosted_link.access_token``.
        approvals: The connection's tool modes; ``x`` is ``auto`` by default.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "hosted_api_url", "https://api.hosted.test")
    monkeypatch.setattr(settings, "hosted_app_url", "https://hosted.example.test")
    monkeypatch.setattr(
        gateway_module.hosted_link,
        "mcp_connections",
        lambda engine, username: [
            {
                "id": "c-1",
                "name": "linear",
                "status": "connected",
                "enabled": True,
                "tool_approvals": approvals if approvals is not None else {"x": "auto"},
            }
        ],
    )
    monkeypatch.setattr(gateway_module.hosted_link, "access_token", token_source)
    # Only the broker resolves the hosted name; this test's own calls still reach the local gateway.
    public = SimpleNamespace(
        getaddrinfo=lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))],
        SOCK_STREAM=socket.SOCK_STREAM,
        gaierror=socket.gaierror,
    )
    monkeypatch.setattr(mcp_broker, "socket", public)


@pytest.mark.parametrize(
    ("code", "status"),
    [("hosted_link.not_linked", 409), ("hosted_link.revoked", 401), ("hosted_link.unreachable", 503)],
)
def test_a_mac_desktop_token_failure_is_a_tool_error_on_the_http_path(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, code: str, status: int
) -> None:
    """A desktop token that the Mac cannot get answers the box with an error; the connection stays up.

    Args:
        gateway: Funded real HTTP gateway fixture.
        monkeypatch: Pytest fixture.
        code: The hosted link error.
        status: Its HTTP status.
    """

    def unlinked(engine: Any, username: str) -> str:
        """Fail as the hosted link does.

        Args:
            engine: Database engine.
            username: Account.

        Returns:
            Never.

        Raises:
            DomainError: Always.
        """
        raise DomainError(code, status=status)

    _mac_account(monkeypatch, unlinked)
    notices: list[tuple[str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, fields))
    gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)
    relay = gateway.bind_mcp_relay(_proposer_relay(1), ["linear"])["token"]
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "x", "arguments": {}}}

    answers = [
        httpx.post(f"{gateway.url}/mcp/linear", json=call, headers={"Authorization": f"Bearer {relay}"})
        for _ in range(2)
    ]

    assert [answer.status_code for answer in answers] == [422, 422]
    assert answers[0].json()["error"]["code"] == "unpriced_operation"
    assert notices == [("connector.hosted_link_failed", {"connector": "linear", "reason": code})]


def test_a_mac_desktop_token_failure_is_a_tool_error_on_the_mailbox_path(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A box that calls a connector while the Mac is not linked gets an error answer, and its step goes on.

    Args:
        gateway: Funded real HTTP gateway fixture.
        monkeypatch: Pytest fixture.
    """

    def unlinked(engine: Any, username: str) -> str:
        """Fail as an unlinked Mac does.

        Args:
            engine: Database engine.
            username: Account.

        Returns:
            Never.

        Raises:
            DomainError: Always.
        """
        raise DomainError("hosted_link.not_linked", status=409)

    _mac_account(monkeypatch, unlinked)
    gateway.bind_sandbox(
        SandboxBroker(
            LocalSubprocessRuntime(),
            image=IMAGE,
            max_lifetime_seconds=30,
            command_runner=ModelMailbox(gateway.dispatch_guest).run,
        ),
        image=IMAGE,
        lifetime_seconds=30,
    )
    protected = gateway.protect_payload(
        {"model_config": {"name": "fixture/text"}}, managed_key="upstream-secret", account_connectors=True
    )
    descriptor = protected["_budget_gateway_descriptor"]
    relay = gateway.bind_mcp_relay(_proposer_relay(1), ["linear"])["token"]
    source = (
        "import json, os, urllib.error, urllib.request\n"
        "body=json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'x','arguments':{}}}).encode()\n"
        "req=urllib.request.Request(os.environ['OPENAI_BASE_URL']+'/mcp/linear', data=body, method='POST', "
        "headers={'Content-Type':'application/json'})\n"
        "try:\n"
        "    urllib.request.urlopen(req)\n"
        "except urllib.error.HTTPError as error:\n"
        "    print(error.code)\n"
    )
    runtime = RemoteSandboxRuntime(descriptor["url"], descriptor["control_token"])
    session = runtime.open(SandboxSpec(lifetime_seconds=30, image=IMAGE, network_disabled=True))
    session.write_files({"check.py": source})
    try:
        result = session.run("python3 check.py", env={MCP_TOKEN_ENV: relay}, timeout_seconds=25)
    finally:
        session.close()

    assert result.ok, result.stderr
    assert result.stdout.strip() == "422"


def _refusing_proxy(
    monkeypatch: pytest.MonkeyPatch,
    error: dict[str, Any] | None = None,
    *,
    refusal: httpx.Response | None = None,
    tool_result: dict[str, Any] | None = None,
) -> None:
    """Answer each hosted proxy ``tools/call`` with this JSON-RPC error, this HTTP answer, or this tool result.

    Args:
        monkeypatch: Pytest fixture used to replace the broker transport.
        error: The JSON-RPC error object.
        refusal: The HTTP answer to each tool call, such as a 401 to the desktop token.
        tool_result: The tool result, such as the Codex auth failure that ``mcp_proxy`` sends.
    """

    def respond(request: httpx.Request) -> httpx.Response:
        """Serve the MCP handshake and the roster, and refuse each tool call.

        Args:
            request: The broker's request.

        Returns:
            The JSON-RPC answer.
        """
        if request.method != "POST":
            return httpx.Response(405)
        body = json.loads(request.content)
        method = body["method"]
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result = {
                "protocolVersion": mcp_types.LATEST_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hosted-proxy", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [{"name": "x", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}}]
            }
        elif refusal is not None:
            return refusal
        elif tool_result is not None:
            result = tool_result
        else:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": error})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(respond))


@pytest.mark.parametrize(
    ("error", "event", "fields"),
    [
        (
            {
                "code": -32001,
                "message": "Sign in again.",
                "data": {
                    "reason": "reauthentication_required",
                    "reconnect_url": "https://hosted.example.test/?settings=connectors&connection=c-1",
                },
            },
            "connector.reauthentication_required",
            {
                "connector": "linear",
                "reason": "reauthentication_required",
                "reconnect_url": "https://hosted.example.test/?settings=connectors&connection=c-1",
            },
        ),
        (
            {
                "code": -32002,
                "message": "This tool needs an approval to run.",
                "data": {"reason": "approval_required", "tool": "x", "approval": "approve"},
            },
            "connector.approval_required",
            {"connector": "linear", "tool": "x", "approval": "approve", "reason": "approval_required"},
        ),
    ],
)
def test_a_hosted_proxy_refusal_on_the_mac_writes_one_run_log_notice(
    gateway: ModelGateway,
    monkeypatch: pytest.MonkeyPatch,
    error: dict[str, Any],
    event: str,
    fields: dict[str, str],
) -> None:
    """A sign-in that ends mid-run, or a tool that now needs an approval, gives one notice and a tool error.

    Args:
        gateway: Funded real HTTP gateway fixture.
        monkeypatch: Pytest fixture.
        error: The hosted proxy's JSON-RPC error.
        event: The expected run log event.
        fields: The expected notice fields.
    """
    _mac_account(monkeypatch, lambda engine, username: "desktop-token")
    _refusing_proxy(monkeypatch, error)
    notices: list[tuple[str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, fields))
    token = gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)[CONNECTOR_ROUTES_KEY][
        "linear"
    ]["token"]

    for _ in range(2):
        with pytest.raises(ValueError, match="refused"):
            _tool_call(gateway, token, "x")

    assert notices == [(event, fields)]


def test_a_tool_that_needs_an_approval_tells_the_agent_runs_cannot_approve_and_never_reaches_the_endpoint(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real broker answers a non-auto tool with the gate's reason, not ``User declined``: no user was asked."""
    _mac_account(monkeypatch, lambda engine, username: "desktop-token", {"x": "auto", "y": "prompt"})
    methods: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        """Serve the MCP handshake, a roster of ``x`` and ``y``, and each tool call.

        Args:
            request: The broker's request.

        Returns:
            The JSON-RPC answer.
        """
        if request.method != "POST":
            return httpx.Response(405)
        body = json.loads(request.content)
        methods.append(body["method"])
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        if body["method"] == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": mcp_types.LATEST_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hosted-proxy", "version": "1"},
            }
        elif body["method"] == "tools/list":
            result = {"tools": [{"name": name, "inputSchema": {"type": "object"}} for name in ("x", "y")]}
        else:
            result = {"content": [{"type": "text", "text": "ran"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(respond))
    notices: list[tuple[str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, fields))
    token = gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)[CONNECTOR_ROUTES_KEY][
        "linear"
    ]["token"]

    answer = _tool_call(gateway, token, "y")

    assert answer["result"] == {
        "content": [
            {
                "type": "text",
                "text": (mcp_oauth_client.unattended_tool_refusal({"y": "prompt"}, "linear", "y", None) or ("", ""))[1],
            }
        ],
        "isError": True,
    }
    assert notices == [
        (
            "connector.approval_required",
            {"connector": "linear", "tool": "y", "approval": "prompt", "reason": "approval_required"},
        )
    ]
    assert "tools/call" not in methods


def test_a_mode_change_during_a_mac_run_writes_the_proxy_refusal_to_the_run_log(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run started with ``x`` in Auto; the proxy now refuses it, and its mark gives one run log notice."""
    _mac_account(monkeypatch, lambda engine, username: "desktop-token")
    refusal = {
        "content": [{"type": "text", "text": "The tool x of the connector linear needs your approval."}],
        "isError": True,
        "_meta": {"skynet": {"approval_required": {"tool": "x", "approval": "prompt", "auto_would_run": None}}},
    }
    _refusing_proxy(monkeypatch, tool_result=refusal)
    notices: list[tuple[str, str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, message, fields))
    token = gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)[CONNECTOR_ROUTES_KEY][
        "linear"
    ]["token"]

    answers = [_tool_call(gateway, token, "x") for _ in range(2)]

    assert all(answer["result"]["isError"] is True for answer in answers)
    assert [(event, fields) for event, _message, fields in notices] == [
        (
            "connector.approval_required",
            {"connector": "linear", "tool": "x", "approval": "prompt", "reason": "approval_required"},
        )
    ]
    assert "marks it as safe" in notices[0][1]


def test_a_codex_auth_failure_from_the_hosted_proxy_on_the_mac_writes_one_reconnect_notice(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proxy's Codex auth failure reaches the agent as a tool error, and the run log gets the reconnect URL once."""
    _mac_account(monkeypatch, lambda engine, username: "desktop-token")
    failure = {
        "content": [{"type": "text", "text": "Sign in to the connector linear again."}],
        "isError": True,
        "_meta": {
            "_codex_apps": {
                "connector_auth_failure": {
                    "is_auth_failure": True,
                    "connector_id": "c-1",
                    "connector_name": "linear",
                    "install_url": "https://hosted.example.test/?settings=connectors&connection=c-1",
                    "auth_reason": "reauthentication_required",
                    "link_id": "c-1",
                    "error_code": "mcp_endpoint.unauthorized",
                    "error_action": "reconnect",
                }
            }
        },
    }
    _refusing_proxy(monkeypatch, tool_result=failure)
    notices: list[tuple[str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, fields))
    token = gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)[CONNECTOR_ROUTES_KEY][
        "linear"
    ]["token"]

    answers = [_tool_call(gateway, token, "x") for _ in range(2)]

    assert all(answer["result"]["isError"] is True for answer in answers)
    assert answers[0]["result"]["_meta"] == failure["_meta"]
    assert notices == [
        (
            "connector.reauthentication_required",
            {
                "connector": "linear",
                "reason": "reauthentication_required",
                "reconnect_url": "https://hosted.example.test/?settings=connectors&connection=c-1",
            },
        )
    ]


@pytest.mark.parametrize("challenge", ['Bearer error="invalid_token"', "", 'Bearer error="insufficient_scope"'])
def test_a_hosted_proxy_that_refuses_the_desktop_token_writes_one_hosted_link_notice(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, challenge: str
) -> None:
    """Hosted refuses the Mac's desktop token, as after the link is revoked: one notice, with no token in it.

    Args:
        gateway: Funded real HTTP gateway fixture.
        monkeypatch: Pytest fixture.
        challenge: The proxy's ``WWW-Authenticate`` header.
    """
    _mac_account(monkeypatch, lambda engine, username: "desktop-token")
    _refusing_proxy(monkeypatch, refusal=httpx.Response(401, headers={"WWW-Authenticate": challenge}))
    notices: list[tuple[str, str, dict[str, Any]]] = []
    gateway.run_log = lambda event, message, fields: notices.append((event, message, fields))
    token = gateway.protect_payload({}, managed_key="upstream-secret", account_connectors=True)[CONNECTOR_ROUTES_KEY][
        "linear"
    ]["token"]

    for _ in range(2):
        with pytest.raises(mcp_broker.McpEndpointAuthError):
            _tool_call(gateway, token, "x")

    assert [(event, fields) for event, _message, fields in notices] == [
        ("connector.hosted_link_failed", {"connector": "linear", "reason": "hosted_link.refused"})
    ]
    assert "desktop-token" not in json.dumps(notices)


class _SlowSet(set):
    """A set whose membership check waits, so parallel threads meet inside a check-and-add."""

    def __contains__(self, item: object) -> bool:
        """Wait, then check.

        Args:
            item: The value to look for.

        Returns:
            Whether the set holds it.
        """
        time.sleep(0.05)
        return super().__contains__(item)


def test_parallel_calls_give_one_connector_read_and_one_notice(
    gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway serves calls on many threads; they share one connector list read and one notice.

    Args:
        gateway: Funded real HTTP gateway fixture.
        monkeypatch: Pytest fixture.
    """
    _mac_account(monkeypatch, lambda engine, username: "desktop-token")
    reads: list[str] = []

    def slow_connections(engine: Any, username: str) -> list[dict[str, Any]]:
        """Answer slowly, as hosted does over the network.

        Args:
            engine: Database engine.
            username: Account.

        Returns:
            One connection.
        """
        reads.append(username)
        time.sleep(0.05)
        return [{"id": "c-1", "name": "linear", "status": "connected", "enabled": True}]

    monkeypatch.setattr(gateway_module.hosted_link, "mcp_connections", slow_connections)
    notices: list[str] = []
    gateway.run_log = lambda event, message, fields: notices.append(event)
    gateway._noticed = _SlowSet()
    threads = [threading.Thread(target=gateway._account_connectors) for _ in range(8)] + [
        threading.Thread(target=gateway._approval_required, args=("linear", "x", "approve", None)) for _ in range(8)
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert reads == ["alice"]
    assert notices == ["connector.approval_required"]


def test_a_notice_for_an_unknown_connector_links_the_connectors_page(gateway: ModelGateway) -> None:
    """With no connection record, the reconnect link opens the connectors page without a connection id.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """
    notices: list[dict[str, Any]] = []
    gateway.run_log = lambda event, message, fields: notices.append(fields)
    gateway._account = {}

    gateway._reauthentication_required("linear")

    assert notices[0]["reconnect_url"].endswith("/?settings=connectors")


def test_remote_runtime_streams_and_metered_mailbox_scrubs_protocol(gateway: ModelGateway) -> None:
    """Round-trip a real guest model request without exposing protocol data in output."""
    gateway.bind_sandbox(
        SandboxBroker(
            LocalSubprocessRuntime(),
            image=IMAGE,
            max_lifetime_seconds=20,
            command_runner=ModelMailbox(gateway.dispatch_guest).run,
        ),
        image=IMAGE,
        lifetime_seconds=20,
    )
    protected = gateway.protect_payload(
        {"model_config": {"name": "fixture/text"}},
        managed_key="upstream-secret",
    )
    descriptor = protected["_budget_gateway_descriptor"]
    route = protected["model_config"]["extra"]["_skynet_budget_route"]
    runtime = RemoteSandboxRuntime(descriptor["url"], descriptor["control_token"])
    session = runtime.open(SandboxSpec(lifetime_seconds=20, image=IMAGE, network_disabled=True))
    source = (
        "import json, os, urllib.request\n"
        "body=json.dumps({'model':'fixture/text','max_tokens':16,'messages':[{'role':'user','content':'private prompt'}]}).encode()\n"
        "req=urllib.request.Request(os.environ['OPENAI_BASE_URL']+'/chat/completions', data=body, "
        "headers={'Content-Type':'application/json','Authorization':'Bearer '+os.environ['ROLE_TOKEN']})\n"
        "with urllib.request.urlopen(req) as response: print(json.load(response)['choices'][0]['message']['content'])\n"
    )
    session.write_files({"check.py": source})
    output = []
    try:
        result = session.run(
            "python3 check.py",
            env={"ROLE_TOKEN": route["token"]},
            timeout_seconds=15,
            on_output=lambda stream, text: output.append(text),
        )
    finally:
        session.close()
    assert result.ok
    assert result.stdout.strip() == "OK"
    assert "private prompt" not in result.stdout
    assert "APP_MODEL_" not in "".join(output)
    assert gateway.runtime.service.get(gateway.runtime.budget_id, "alice").setup_spent_cents == Decimal("0.1")
    assert "upstream-secret" not in json.dumps(protected)


def test_mailbox_retries_have_independent_coverage_and_duplicate_frames_do_not_redispatch(
    gateway: ModelGateway,
) -> None:
    """Cover two physical attempts separately while deduplicating one delivery replay."""
    gateway._client.close()
    posts: list[httpx.Request] = []
    holds: list[Decimal] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Record the atomic hold visible before each physical provider request."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        posts.append(request)
        holds.append(gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username).reserved_cents)
        attempt = len(posts)
        return httpx.Response(
            503 if attempt == 1 else 200,
            json={
                "id": f"retry-{attempt}",
                "usage": {"cost": "0.001"},
                "choices": [{"message": {"content": "retry" if attempt == 1 else "OK"}}],
            },
        )

    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    protected = gateway.protect_payload(
        {"model_config": {"name": "fixture/text"}},
        managed_key="upstream-secret",
    )
    route = protected["model_config"]["extra"][ROUTE_KEY]
    body = base64.b64encode(
        json.dumps(
            {
                "model": "fixture/text",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "retry safely"}],
            }
        ).encode()
    ).decode()
    documents = [
        {
            "id": "a" * 32,
            "path": "/v1/chat/completions",
            "body": body,
            "headers": {"authorization": f"Bearer {route['token']}"},
        },
        {
            "id": "b" * 32,
            "path": "/v1/chat/completions",
            "body": body,
            "headers": {"authorization": f"Bearer {route['token']}"},
        },
    ]

    class ReplaySession:
        """Emit one mailbox frame twice before a distinct retry frame."""

        def __init__(self) -> None:
            """Create an inspectable in-memory guest filesystem."""
            self.files: dict[str, str] = {}
            self.retried = threading.Event()

        def write_files(self, files: dict[str, str]) -> None:
            """Persist supervisor inputs and responses by guest path."""
            self.files.update(files)
            if any(path.endswith(f"/{documents[1]['id']}.json") for path in files):
                self.retried.set()

        def run(self, _command: str, **kwargs: Any) -> CommandResult:
            """Replay the first delivery frame, emit the real retry, and end once the retry is answered."""
            config_path = next(path for path in self.files if path.endswith("/config.json"))
            prefix = json.loads(self.files[config_path])["prefix"]
            output = kwargs["on_output"]
            output("stdout", prefix + json.dumps(documents[0]) + "\n")
            output("stdout", prefix + json.dumps(documents[0]) + "\n")
            output("stdout", prefix + json.dumps(documents[1]) + "\n")
            # The guest waits for its answers; a call still queued when the command ends gets none (SKY-658).
            assert self.retried.wait(5)
            return CommandResult(exit_code=0)

    ModelMailbox(gateway.dispatch_guest, concurrency=1).run(ReplaySession(), "ignored")

    assert len(posts) == 2
    assert len(holds) == 2
    assert all(hold > 0 for hold in holds)
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username)
    assert snapshot.setup_spent_cents == Decimal("0.2")
    assert snapshot.reserved_cents == 0
    with Session(gateway.runtime.service._engine) as session:
        operations = session.scalars(
            select(ExecutionOperationModel).order_by(ExecutionOperationModel.operation_key)
        ).all()
    assert [(operation.operation_key, operation.state) for operation in operations] == [
        ("model-attempt:" + "a" * 32, "settled"),
        ("model-attempt:" + "b" * 32, "settled"),
    ]


class _OneCallSession:
    """Emit one mailbox frame and keep the parent's answer."""

    def __init__(self, document: dict[str, Any]) -> None:
        """Hold the one frame and an inspectable in-memory guest filesystem.

        Args:
            document: The mailbox request frame the guest sends.
        """
        self.document = document
        self.files: dict[str, str] = {}

    def write_files(self, files: dict[str, str]) -> None:
        """Persist supervisor inputs and responses by guest path."""
        self.files.update(files)

    def run(self, _command: str, **kwargs: Any) -> CommandResult:
        """Send the one model request frame."""
        config_path = next(path for path in self.files if path.endswith("/config.json"))
        prefix = json.loads(self.files[config_path])["prefix"]
        kwargs["on_output"]("stdout", prefix + json.dumps(self.document) + "\n")
        return CommandResult(exit_code=0)

    def answer(self) -> dict[str, Any]:
        """Return the parent's answer to the frame."""
        name = f"{self.document['id']}.json"
        return json.loads(next(text for path, text in self.files.items() if path.endswith(name)))


def _costless_responses_call(
    gateway: ModelGateway, generation: Callable[[int], httpx.Response]
) -> tuple[dict[str, Any], int]:
    """Send one guest Responses call whose stream ends with token usage and no cost.

    Args:
        gateway: Parent protocol over the capped fixture budget.
        generation: Answers the n-th ``/generation`` lookup, counted from 1.

    Returns:
        The mailbox answer and the number of ``/generation`` lookups.
    """
    final = {
        "id": "gen-codex-1",
        "status": "completed",
        "output": [],
        "usage": {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15},
    }
    answer, lookups, _ = _responses_call(gateway, final, generation)
    return answer, lookups


def _responses_call(
    gateway: ModelGateway, final: dict[str, Any], generation: Callable[[int], httpx.Response]
) -> tuple[dict[str, Any], int, httpx.Headers]:
    """Send one guest Responses call whose stream ends with the given final response.

    Args:
        gateway: Parent protocol over the capped fixture budget.
        final: The ``response`` object of the closing ``response.completed`` event.
        generation: Answers the n-th ``/generation`` lookup, counted from 1.

    Returns:
        The mailbox answer, the number of ``/generation`` lookups, and the
        headers the provider received on the Responses call.
    """
    gateway._client.close()
    lookups = 0
    sent: list[httpx.Headers] = []
    created = {
        "type": "response.created",
        "sequence_number": 0,
        "response": {"id": final["id"], "status": "in_progress"},
    }
    delta = {
        "type": "response.output_text.delta",
        "sequence_number": 1,
        "item_id": "msg-1",
        "output_index": 0,
        "content_index": 0,
        "delta": "ok",
    }
    completed = {"type": "response.completed", "sequence_number": 2, "response": final}
    stream = (
        ": OPENROUTER PROCESSING\n\n"
        f"event: response.created\ndata: {json.dumps(created)}\n\n"
        f"event: response.output_text.delta\ndata: {json.dumps(delta)}\n\n"
        f"event: response.completed\ndata: {json.dumps(completed)}\n\n"
        "data: [DONE]\n\n"
    ).encode()

    def provider(request: httpx.Request) -> httpx.Response:
        """Serve prices, the Responses stream, and the scripted generation lookups."""
        nonlocal lookups
        if request.url.path.endswith("/endpoints"):
            return httpx.Response(200, json={"data": CATALOG})
        if request.url.path == "/api/v1/generation":
            lookups += 1
            return generation(lookups)
        assert request.url.path == "/api/v1/responses"
        sent.append(request.headers)
        return httpx.Response(200, content=stream, headers={"content-type": "text/event-stream; charset=utf-8"})

    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    protected = gateway.protect_payload({"model_config": {"name": "fixture/text"}}, managed_key="upstream-secret")
    route = protected["model_config"]["extra"][ROUTE_KEY]
    body = {"model": "fixture/text", "input": [{"role": "user", "content": "propose"}], "stream": True}
    session = _OneCallSession(
        {
            "id": "c" * 32,
            "path": "/v1/responses",
            "body": base64.b64encode(json.dumps(body).encode()).decode(),
            "headers": {"authorization": f"Bearer {route['token']}"},
        }
    )
    ModelMailbox(gateway.dispatch_guest, concurrency=1).run(session, "ignored")
    return session.answer(), lookups, sent[0]


def _openrouter_response(metadata: bool) -> dict[str, Any]:
    """Build a final OpenRouter Responses object in the documented shape.

    The usage follows the Responses ``Usage`` schema: ``is_byok`` is optional
    and absent here, and ``upstream_inference_cost`` is a number. The id uses
    the documented ``resp_`` prefix, which ``/generation`` does not accept.

    Args:
        metadata: Include the opt-in ``openrouter_metadata`` with ``is_byok``.

    Returns:
        The ``response`` object of a ``response.completed`` event.
    """
    final: dict[str, Any] = {
        "id": "resp_0a1b2c3d4e5f",
        "object": "response",
        "created_at": 1700000000,
        "completed_at": 1700000004,
        "model": "fixture/text",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "msg-1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "ok", "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 12,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 3,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 15,
            "cost": 0.002,
            "cost_details": {
                "upstream_inference_cost": 0.002,
                "upstream_inference_input_cost": 0.0012,
                "upstream_inference_output_cost": 0.0008,
            },
        },
    }
    if metadata:
        final["openrouter_metadata"] = {
            "attempt": 1,
            "endpoints": {
                "available": [{"model": "fixture/text", "provider": "Fixture", "selected": True}],
                "total": 1,
            },
            "is_byok": False,
            "region": "iad",
            "requested": "fixture/text",
            "strategy": "direct",
            "summary": "available=1, selected=Fixture",
        }
    return final


def test_a_real_shape_responses_stream_settles_from_its_metadata(gateway: ModelGateway) -> None:
    """Settle a managed Responses call from its own receipt when only the metadata names BYOK (SKY-664).

    Args:
        gateway: Parent protocol over the capped fixture budget.
    """
    answer, lookups, headers = _responses_call(gateway, _openrouter_response(metadata=True), lambda _n: _not_found())

    assert answer["status"] == 200, base64.b64decode(answer["body"])
    assert headers["x-openrouter-metadata"] == "enabled"
    assert lookups == 0
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username)
    assert snapshot.setup_spent_cents == Decimal("0.2")
    assert snapshot.reserved_cents == 0
    assert snapshot.pending_operations == 0


def test_an_ambiguous_responses_receipt_with_a_resp_id_is_held_without_lookups(
    gateway: ModelGateway, caplog: pytest.LogCaptureFixture
) -> None:
    """Hold a call whose BYOK scope stays unknown, and skip lookups /generation cannot answer (SKY-664).

    Args:
        gateway: Parent protocol over the capped fixture budget.
        caplog: Captures the dispatch warning.
    """
    with caplog.at_level("WARNING", logger=model_dispatch.__name__):
        answer, lookups, _ = _responses_call(gateway, _openrouter_response(metadata=False), lambda _n: _not_found())

    assert answer["status"] == 424
    assert lookups == 0
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username)
    assert snapshot.pending_operations == 1
    assert snapshot.reserved_cents > 0
    assert any("/generation does not accept this id" in record.getMessage() for record in caplog.records)


def _generation_record(model: str = "fixture/text") -> httpx.Response:
    """Answer a generation lookup with a confirmed $0.002 bill.

    Args:
        model: The model the record names.

    Returns:
        The provider's generation answer.
    """
    record = {
        "id": "gen-codex-1",
        "model": model,
        "api_type": "responses",
        "provider_name": "Fixture",
        "streamed": True,
        "native_tokens_prompt": 12,
        "native_tokens_completion": 3,
        "native_tokens_reasoning": 0,
        "total_cost": 0.002,
        "usage": 0.002,
        "upstream_inference_cost": 0.0012,
        "is_byok": False,
    }
    return httpx.Response(200, json={"data": record})


def _not_found() -> httpx.Response:
    """Answer a generation lookup the way OpenRouter does before it indexes the bill."""
    return httpx.Response(404, json={"error": {"message": "Generation not found"}})


def test_responses_stream_without_cost_settles_when_a_later_generation_lookup_finds_it(
    gateway: ModelGateway,
) -> None:
    """Settle a Codex Responses call whose cost OpenRouter indexes only after the first lookup (SKY-657).

    Args:
        gateway: Parent protocol over the capped fixture budget.
    """
    answer, lookups = _costless_responses_call(gateway, lambda n: _not_found() if n == 1 else _generation_record())

    assert answer["status"] == 200, base64.b64decode(answer["body"])
    assert lookups == 2
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username)
    assert snapshot.setup_spent_cents == Decimal("0.2")
    assert snapshot.reserved_cents == 0
    assert snapshot.pending_operations == 0


def test_a_generation_model_mismatch_is_not_retried(gateway: ModelGateway) -> None:
    """Hold a call at once when the generation record names another model; time cannot change it.

    Args:
        gateway: Parent protocol over the capped fixture budget.
    """
    answer, lookups = _costless_responses_call(gateway, lambda _n: _generation_record("fixture/other"))

    assert answer["status"] == 424
    assert lookups == 1
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username)
    assert snapshot.pending_operations == 1


def test_an_unindexed_generation_is_retried_then_held_with_its_reason_logged(
    gateway: ModelGateway, caplog: pytest.LogCaptureFixture
) -> None:
    """Ask once and once per backoff delay, then hold the call and log why no cost came back.

    Args:
        gateway: Parent protocol over the capped fixture budget.
        caplog: Captures the dispatch warning.
    """
    with caplog.at_level("WARNING", logger=model_dispatch.__name__):
        answer, lookups = _costless_responses_call(gateway, lambda _n: _not_found())

    assert answer["status"] == 424
    assert json.loads(base64.b64decode(answer["body"]))["error"]["type"] == "usage_pending"
    assert lookups == 1 + len(model_dispatch.GENERATION_LOOKUP_DELAYS) == 4
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username)
    assert snapshot.pending_operations == 1
    assert snapshot.reserved_cents > 0
    assert any(
        "an answer with no cost" in record.getMessage() and "HTTP 404" in record.getMessage()
        for record in caplog.records
    )


def test_mailbox_names_this_calls_pending_usage_not_previous_usage() -> None:
    """Tell the guest that its own call's usage is pending, not some earlier call's (SKY-657)."""

    def dispatch(*_args: Any) -> ModelHTTPResult:
        """Fail the way the runtime fails a dispatched call without a confirmed cost."""
        raise UsagePendingError("Provider usage is not yet confirmed; the reservation remains active.")

    session = _OneCallSession(
        {"id": "d" * 32, "path": "/v1/responses", "body": base64.b64encode(b"{}").decode(), "headers": {}}
    )
    ModelMailbox(dispatch, concurrency=1).run(session, "ignored")

    answer = session.answer()
    error = json.loads(base64.b64decode(answer["body"]))["error"]
    assert answer["status"] == 424
    assert error["type"] == "usage_pending"
    assert "Previous" not in error["message"]
    assert error["message"].startswith("Provider usage is not yet confirmed")


def test_cost_ceiling_is_the_total_or_what_the_account_can_fund(gateway: ModelGateway) -> None:
    """Hand a guest a capped budget's total and an uncapped budget's account allowance.

    Args:
        gateway: Parent protocol over the capped fixture budget.
    """
    assert gateway.cost_ceiling_cents() == 20
    ledger = gateway.runtime.service
    uncapped = ledger.create("alice", 1, idempotency_key="uncapped", uncapped=True)
    other = ModelGateway(BudgetRuntime(ledger, username="alice", budget_id=uncapped.id, generation=0, phase="run"))
    try:
        ceiling = other.cost_ceiling_cents()
    finally:
        other.close()
    assert ceiling == int(uncapped.available_cents) > uncapped.total_cents


def test_bound_evaluator_answers_only_its_capability(gateway: ModelGateway) -> None:
    """A parent-owned evaluator serves the guest's scoring requests behind its own token."""
    received: list[Any] = []

    class _Evaluator:
        """Echo the candidate back as its score."""

        def dispatch(self, body: Any) -> ModelHTTPResult:
            """Record the request and score it.

            Args:
                body: The guest's request.

            Returns:
                A fixed score.
            """
            received.append(body)
            return ModelHTTPResult(200, "application/json", b'{"score": 0.5}')

    route = gateway.bind_evaluator(_Evaluator())
    with pytest.raises(ValueError, match="already owns an evaluator"):
        gateway.bind_evaluator(_Evaluator())
    body = {"candidate": "diff", "case": None}
    reply = httpx.post(
        f"{route['url']}/_evaluator", headers={"Authorization": f"Bearer {route['token']}"}, json=body, trust_env=False
    )
    assert reply.json() == {"score": 0.5}
    assert received == [body]
    refused = httpx.post(
        f"{route['url']}/_evaluator", headers={"Authorization": "Bearer wrong"}, json=body, trust_env=False
    )
    assert refused.status_code == 401
    assert len(received) == 1


def test_parent_registry_box_is_funded_but_unreachable_from_the_guest_route(gateway: ModelGateway) -> None:
    """Fund the parent's box, keep its hosts out of the guest's descriptor, and refuse them remotely."""
    gateway.bind_sandbox(
        SandboxBroker(LocalSubprocessRuntime(), image=IMAGE, max_lifetime_seconds=20),
        image=IMAGE,
        lifetime_seconds=20,
    )
    with pytest.raises(ValueError, match="Fund"):
        gateway.parent_sandbox_runtime()
    gateway.fund_parent_sandbox(PACKAGE_REGISTRY_HOSTS)
    protected = gateway.protect_payload({"model_config": {"name": "fixture/text"}}, managed_key="upstream-secret")
    descriptor = protected["_budget_gateway_descriptor"]

    assert PARENT_HOSTS_KEY not in descriptor
    assert "pypi.org" not in json.dumps(descriptor)
    remote = RemoteSandboxRuntime(descriptor["url"], descriptor["control_token"])
    with pytest.raises(ServiceError, match="network access"):
        remote.open(SandboxSpec(lifetime_seconds=20, image=IMAGE, allowed_hosts=("pypi.org",)))
    gateway.parent_sandbox_runtime()


def test_a_guest_box_reaches_only_the_hosts_the_gateway_granted(gateway: ModelGateway) -> None:
    """Refuse guest hosts before the grant and outside it, and open a box to a granted registry (E57)."""
    with pytest.raises(ValueError, match="no sandbox broker"):
        gateway.allow_guest_hosts(PROPOSER_REGISTRY_HOSTS)
    gateway.bind_sandbox(
        SandboxBroker(LocalSubprocessRuntime(), image=IMAGE, max_lifetime_seconds=20),
        image=IMAGE,
        lifetime_seconds=20,
    )
    protected = gateway.protect_payload({"model_config": {"name": "fixture/text"}}, managed_key="upstream-secret")
    descriptor = protected["_budget_gateway_descriptor"]
    remote = RemoteSandboxRuntime(descriptor["url"], descriptor["control_token"])
    with pytest.raises(ServiceError, match="network access"):
        remote.open(SandboxSpec(lifetime_seconds=20, image=IMAGE, allowed_hosts=("pypi.org",)))

    gateway.allow_guest_hosts(PROPOSER_REGISTRY_HOSTS)

    remote.open(SandboxSpec(lifetime_seconds=20, image=IMAGE, allowed_hosts=("pypi.org",))).close()
    with pytest.raises(ServiceError, match="network access"):
        remote.open(SandboxSpec(lifetime_seconds=20, image=IMAGE, allowed_hosts=("raw.githubusercontent.com",)))


EMBEDDING_CATALOG = {
    "id": SHINKA_EMBEDDING_MODEL,
    "architecture": {"output_modalities": ["embeddings"]},
    "endpoints": [
        {
            "tag": "openai",
            "provider_name": "OpenAI",
            "context_length": 8192,
            "pricing": {"prompt": "0.00000002", "completion": "0"},
        }
    ],
}


@pytest.mark.parametrize("novelty", [True, False])
def test_shinka_novelty_adds_a_billed_embeddings_route(gateway: ModelGateway, novelty: bool) -> None:
    """Give only a duplicate-rejecting ShinkaEvolve run an embeddings route, billed as optimization.

    Args:
        gateway: Parent protocol over the funded fixture budget.
        novelty: Whether the run turns duplicate rejection on.
    """
    sent: list[tuple[str, dict[str, Any]]] = []

    def provider(request: httpx.Request) -> httpx.Response:
        """Serve the embeddings catalog and a measured embeddings answer.

        Args:
            request: Outbound provider request.

        Returns:
            The fake provider's answer.
        """
        if request.method == "GET":
            catalog = EMBEDDING_CATALOG if "embedding" in str(request.url) else CATALOG
            return httpx.Response(200, json={"data": catalog})
        sent.append((request.url.path, json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "id": "embedding-generation",
                "object": "list",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
                "usage": {"prompt_tokens": 3, "total_tokens": 3, "cost": "0.0001"},
            },
        )

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    protected = gateway.protect_payload(
        {"shinka": {"novelty": novelty}, "reflection_model_config": {"name": "fixture/text"}},
        managed_key="provider-secret",
    )
    route = protected["reflection_model_config"]["extra"][ROUTE_KEY]
    if not novelty:
        assert EMBEDDING_ROUTE_KEY not in route
        return
    embedding = route[EMBEDDING_ROUTE_KEY]
    assert embedding["model"] == SHINKA_EMBEDDING_MODEL
    assert embedding["role"] == "optimization"
    assert "provider-secret" not in json.dumps(protected)
    forward = model_forwarder(protected)
    body = {"model": SHINKA_EMBEDDING_MODEL, "input": ["def f(): pass"]}
    tags = {USAGE_TAGS_HEADER: encode_tags({"caller": CALLER_PROPOSER, "kind": "embedding"})}
    with pytest.raises(ValueError, match="unknown metered model capability"):
        forward(route["token"], "/v1/embeddings", body, {})
    with pytest.raises(ValueError, match="unknown metered model capability"):
        forward(embedding["token"], "/v1/chat/completions", body, {})
    chat = httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {embedding['token']}"},
        json={**body, "messages": [{"role": "user", "content": "hi"}]},
        trust_env=False,
    )
    assert chat.status_code == 422
    answer = httpx.post(
        f"{gateway.url}/embeddings",
        headers={"Authorization": f"Bearer {embedding['token']}", **tags},
        json=body,
        trust_env=False,
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"][0]["embedding"] == [0.1, 0.2]
    [(path, upstream)] = sent
    assert path == "/api/v1/embeddings"
    assert upstream["provider"]["only"] == ["openai"]
    snapshot = gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username)
    assert snapshot.setup_spent_cents == Decimal("0.01")
    with Session(gateway.runtime.service._engine) as session:
        [operation] = session.scalars(select(ExecutionOperationModel)).all()
        [evidence] = session.scalars(select(ExecutionUsageEvidenceModel)).all()
    assert operation.state == "settled"
    assert operation.role == "optimization"
    assert evidence.evidence["tags"] == {"caller": CALLER_PROPOSER, "kind": "embedding"}


def test_readiness_probes_skip_the_novelty_embeddings_route(gateway: ModelGateway) -> None:
    """Probe only chat routes, so a novelty run's embeddings route cannot fail setup with a chat call.

    Args:
        gateway: Parent protocol over the funded fixture budget.
    """
    protected = gateway.protect_payload(
        {"shinka": {"novelty": True}, "reflection_model_config": {"name": "fixture/text"}},
        managed_key="provider-secret",
    )
    route = protected["reflection_model_config"]["extra"][ROUTE_KEY]
    assert [probe["token"] for probe in gateway.model_routes()] == [route["token"]]
    assert _verify_model_routes(gateway, native=False) == [
        {"key": "model.optimization", "status": "succeeded", "field": "optimization"}
    ]


def test_readiness_probes_skip_parent_only_routes(gateway: ModelGateway) -> None:
    """A route only the parent calls, such as a rule judge, is not probed as one of the run's model roles.

    Args:
        gateway: Parent protocol over the funded fixture budget.
    """
    guest = gateway.register(
        model="fixture/text", api_key="provider-secret", role="optimization", policy=ChargePolicy("managed_model")
    )
    gateway.register(
        model="fixture/text",
        api_key="provider-secret",
        role="judge",
        policy=ChargePolicy("managed_model"),
        parent_only=True,
    )

    assert [probe["token"] for probe in gateway.model_routes()] == [guest["token"]]


class _FlakyGet:
    """Fail a set number of budget-state reads before answering."""

    def __init__(self, failures: int) -> None:
        """Remember how many reads time out before one succeeds.

        Args:
            failures: Reads that raise a transport timeout first.
        """
        self.failures = failures
        self.calls = 0

    def __call__(self, url: str, **_: Any) -> httpx.Response:
        """Time out until the failures are used up, then report an open budget.

        Args:
            url: Requested budget-state endpoint.

        Returns:
            An open budget state.

        Raises:
            httpx.ReadTimeout: While failures remain.
        """
        self.calls += 1
        if self.calls <= self.failures:
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(200, json={"blocked_reason": None}, request=httpx.Request("GET", url))


def test_budget_check_survives_a_slow_relay_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    """One slow relay reply after a finished run is retried, not treated as an interruption."""
    flaky = _FlakyGet(failures=2)
    monkeypatch.setattr(gateway_module.httpx, "get", flaky)
    monkeypatch.setattr(gateway_module.time, "sleep", lambda _: None)
    gateway_module.raise_gateway_stop({"url": "http://relay", "token": "t"})
    assert flaky.calls == 3


def test_budget_check_reports_an_interruption_once_retries_run_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A relay that never answers still surfaces as an infrastructure interruption."""
    flaky = _FlakyGet(failures=10)
    monkeypatch.setattr(gateway_module.httpx, "get", flaky)
    monkeypatch.setattr(gateway_module.time, "sleep", lambda _: None)
    with pytest.raises(InfrastructureInterruptionError):
        gateway_module.raise_gateway_stop({"url": "http://relay", "token": "t"})
    assert flaky.calls == gateway_module._BUDGET_STATE_ATTEMPTS


def test_guest_call_the_limit_refuses_is_remembered(gateway: ModelGateway) -> None:
    """Keep the reason a guest model call was refused for budget, so setup can report the limit.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    class _Route:
        """Refuse every call the way the ledger does when one hold exceeds the limit."""

        def dispatch(self, path: str, body: Any, **kwargs: Any) -> ModelHTTPResult:
            """Raise the ledger's refusal."""
            raise BudgetInsufficientError("The next operation needs up to 135 cents.")

    gateway._routes["fixture-token"] = _Route()  # type: ignore[assignment]
    assert gateway.budget_refusal is None

    try:
        with pytest.raises(BudgetInsufficientError):
            gateway.dispatch_guest("fixture-token", "/v1/chat/completions", {"model": "fixture/text"}, {})
    finally:
        del gateway._routes["fixture-token"]

    assert str(gateway.budget_refusal) == "The next operation needs up to 135 cents."


def test_a_guest_call_can_skip_recording_its_budget_refusal(gateway: ModelGateway) -> None:
    """Raise the refusal but keep ``budget_refusal`` empty, so a check beside the box never reads as the box's (SKY-1037).

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    class _Route:
        """Refuse every call the way the ledger does when one hold exceeds the limit."""

        def dispatch(self, path: str, body: Any, **kwargs: Any) -> ModelHTTPResult:
            """Raise the ledger's refusal."""
            raise BudgetInsufficientError("The next operation needs up to 135 cents.")

    gateway._routes["fixture-token"] = _Route()  # type: ignore[assignment]

    try:
        with pytest.raises(BudgetInsufficientError, match="135 cents"):
            gateway.dispatch_guest(
                "fixture-token", "/v1/chat/completions", {"model": "fixture/text"}, {}, record_refusal=False
            )
    finally:
        del gateway._routes["fixture-token"]

    assert gateway.budget_refusal is None


def test_a_role_observer_sees_each_answered_model_call_of_that_role_only(gateway: ModelGateway) -> None:
    """The rule watch counts the coding agent's model calls, over HTTP and the mailbox, and no other role's.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """
    agent = gateway.register(
        model="fixture/text", api_key="upstream-secret", role="optimization", policy=ChargePolicy("managed_model")
    )
    task = gateway.register(
        model="fixture/text", api_key="upstream-secret", role="task", policy=ChargePolicy("managed_model")
    )
    seen: list[dict[str, Any]] = []

    def observe(body: dict[str, Any]) -> None:
        """Record the call, then fail, which must not reach the agent.

        Args:
            body: The model request.

        Raises:
            RuntimeError: Always.
        """
        seen.append(body)
        raise RuntimeError("observer failed")

    gateway.observe_role("optimization", observe)
    body = {"model": "fixture/text", "max_tokens": 16, "messages": [{"role": "user", "content": "step one"}]}
    response = httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {agent['token']}"},
        json=body,
        trust_env=False,
    )
    mailbox = gateway.dispatch_guest(
        agent["token"], "/v1/chat/completions", {**body, "messages": [{"role": "user", "content": "step two"}]}, {}
    )
    httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {task['token']}"},
        json=body,
        trust_env=False,
    )

    assert response.status_code == 200
    assert mailbox.status == 200
    assert [call["messages"][0]["content"] for call in seen] == ["step one", "step two"]


# A quote makes the JSON-escaped form differ from the raw one (E52 rule 3).
_UPSTREAM_KEY = 'upstream-"secret'


def _record_calls(gateway: ModelGateway) -> PostgresRunCallStore:
    """Bind the gateway to a run-call recorder on its own ledger database.

    Args:
        gateway: Funded real HTTP gateway fixture.

    Returns:
        The store the gateway now writes run calls into.
    """
    store = PostgresRunCallStore(gateway.runtime.service.engine)
    gateway.recorder = CallRecorder(store, "job-1", "", "")
    return store


def test_each_model_call_writes_one_run_call_that_holds_no_secret(gateway: ModelGateway) -> None:
    """Record HTTP and mailbox model calls while an echo provider sends both secrets back.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    def echo(request: httpx.Request) -> httpx.Response:
        """Answer with the upstream credential and the guest body, like a careless echo server.

        Args:
            request: The provider request.

        Returns:
            The catalog for a GET, otherwise the echo.
        """
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        return httpx.Response(
            200,
            json={
                "id": "fixture-generation",
                "usage": {"cost": "0.001"},
                "echo": {"authorization": request.headers["authorization"], "body": request.content.decode()},
                "choices": [{"message": {"content": "OK"}}],
            },
        )

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(echo))
    store = _record_calls(gateway)
    route = gateway.register(
        model="fixture/text", api_key=_UPSTREAM_KEY, role="optimization", policy=ChargePolicy("managed_model")
    )
    body = {"model": "fixture/text", "max_tokens": 16, "messages": [{"role": "user", "content": route["token"]}]}

    reply = httpx.post(
        f"{gateway.url}/chat/completions",
        headers={"Authorization": f"Bearer {route['token']}"},
        json=body,
        trust_env=False,
    )
    mailbox = gateway.dispatch_guest(route["token"], "/v1/chat/completions", body, {})

    assert reply.status_code == mailbox.status == 200
    assert _UPSTREAM_KEY in mailbox.body.decode().replace('\\"', '"')
    calls = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert [(call["kind"], call["target"], call["role"], call["status"]) for call in calls] == [
        ("model", "fixture/text", "optimization", "ok"),
        ("model", "fixture/text", "optimization", "ok"),
    ]
    stored = json.dumps(calls)
    for secret in (route["token"], _UPSTREAM_KEY, json.dumps(_UPSTREAM_KEY)[1:-1], "secret"):
        assert secret not in stored
    assert all("[REDACTED]" in call["request"] and "[REDACTED]" in call["response"] for call in calls)
    assert all(call["duration_ms"] >= 0 and call["started_at"] for call in calls)
    spent = gateway.runtime.service.get(gateway.runtime.budget_id, "alice").setup_spent_cents
    assert spent > 0
    assert all(call["cost_usd"] > 0 for call in calls)
    assert sum(call["cost_usd"] for call in calls) == pytest.approx(float(spent) / 100)


def test_a_byok_model_call_is_recorded_with_no_cost(gateway: ModelGateway) -> None:
    """Leave the cost of a BYOK call empty, because the provider bills the user's own key.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    def provider(request: httpx.Request) -> httpx.Response:
        """Answer a BYOK call with the provider's own usage, which Skynet does not charge.

        Args:
            request: The provider request.

        Returns:
            The model answer.
        """
        return httpx.Response(
            200, json={"id": "byok-generation", "usage": {"cost": "0.001"}, "choices": [{"message": {"content": "OK"}}]}
        )

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    store = _record_calls(gateway)
    route = gateway.register(model="fixture/text", api_key="private", role="task", policy=ChargePolicy("byok_model"))
    body = {"model": "fixture/text", "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]}

    reply = gateway.dispatch_guest(route["token"], "/v1/chat/completions", body, {})

    assert reply.status == 200
    (call,) = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert (call["kind"], call["status"], call["cost_usd"]) == ("model", "ok", None)


def test_a_byok_call_that_the_managed_route_answers_is_recorded_with_its_cost(gateway: ModelGateway) -> None:
    """Record the managed charge of a BYOK call whose key was refused, and redact both keys (SKY-959).

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    def provider(request: httpx.Request) -> httpx.Response:
        """Refuse the user's key, and answer the managed key with an echo of its credential.

        Args:
            request: The provider request.

        Returns:
            The catalog for a GET, the refusal, or the echo.
        """
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        if request.headers["authorization"] == "Bearer private-user-key":
            return httpx.Response(401, json={"error": {"message": "bad key private-user-key"}})
        return httpx.Response(
            200,
            json={
                "id": "fixture-generation",
                "usage": {"cost": "0.001"},
                "echo": request.headers["authorization"],
                "choices": [{"message": {"content": "OK"}}],
            },
        )

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(provider))
    store = _record_calls(gateway)
    route = gateway.register(
        model="fixture/text",
        api_key="private-user-key",
        role="task",
        policy=ChargePolicy("byok_model"),
        fallbacks=[RouteCandidate("fixture/text", _UPSTREAM_KEY, ChargePolicy("managed_model"), OPENROUTER)],
    )
    body = {"model": "fixture/text", "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]}

    reply = gateway.dispatch_guest(route["token"], "/v1/chat/completions", body, {})

    assert reply.status == 200
    (call,) = store.list_calls("job-1", NO_CANDIDATE_ID)
    spent = gateway.runtime.service.get(gateway.runtime.budget_id, "alice").setup_spent_cents
    assert spent > 0
    assert call["cost_usd"] == pytest.approx(float(spent) / 100)
    assert _UPSTREAM_KEY not in json.dumps(call)


def test_each_call_is_recorded_under_the_candidate_its_usage_tags_name(gateway: ModelGateway) -> None:
    """List a box call, a mailbox call and an in-process call under their real candidate ids.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        """Answer the catalog read and each model call.

        Args:
            request: The provider request.

        Returns:
            The catalog for a GET, otherwise one short answer.
        """
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        return httpx.Response(
            200,
            json={"id": "fixture-generation", "usage": {"cost": "0.001"}, "choices": [{"message": {"content": "OK"}}]},
        )

    gateway._client.close()
    gateway._client = httpx.Client(transport=httpx.MockTransport(answer))
    store = _record_calls(gateway)
    route = gateway.register(model="fixture/text", api_key="k", role="task", policy=ChargePolicy("managed_model"))
    body = {"model": "fixture/text", "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]}

    box = httpx.post(
        f"{gateway.url}/chat/completions",
        headers=with_tags_header({"Authorization": f"Bearer {route['token']}"}, {"candidate": 7}),
        json=body,
        trust_env=False,
    )
    mailbox = gateway.dispatch_guest(
        route["token"], "/v1/chat/completions", body, with_tags_header({}, {"candidate": 8})
    )
    with usage_scope(candidate=9):
        in_process = gateway.dispatch_guest(route["token"], "/v1/chat/completions", body, {})
    proposer = gateway.dispatch_guest(route["token"], "/v1/chat/completions", body, {})

    assert box.status_code == mailbox.status == in_process.status == proposer.status == 200
    for candidate in ("7", "8", "9", NO_CANDIDATE_ID):
        [call] = store.list_calls("job-1", candidate)
        assert (call["kind"], call["role"], call["status"]) == ("model", "task", "ok")
    assert store.list_calls("job-1", "") == []


def test_a_refused_and_a_failed_model_call_are_recorded_with_their_reason(gateway: ModelGateway) -> None:
    """Write a budget refusal and a provider failure as run calls, and still raise them.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    class _Route:
        """Refuse the first call for budget, then fail the next one."""

        model = "fixture/text"
        role = "task"
        errors: list[Exception] = [
            BudgetInsufficientError("The next operation needs up to 135 cents."),
            RuntimeError("provider closed the stream"),
        ]

        def dispatch(self, path: str, body: Any, **kwargs: Any) -> ModelHTTPResult:
            """Raise the next error."""
            raise self.errors.pop(0)

    store = _record_calls(gateway)
    gateway._routes["fixture-token"] = _Route()  # type: ignore[assignment]
    try:
        with pytest.raises(BudgetInsufficientError):
            gateway.dispatch_guest("fixture-token", "/v1/chat/completions", {"model": "fixture/text"}, {})
        with pytest.raises(RuntimeError):
            gateway.dispatch_guest("fixture-token", "/v1/chat/completions", {"model": "fixture/text"}, {})
    finally:
        del gateway._routes["fixture-token"]

    refused, failed = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert (refused["kind"], refused["role"], refused["status"]) == ("model", "task", "refused")
    assert refused["failure_reason"] == "BudgetInsufficientError"
    assert failed["status"] == "failed"
    assert failed["failure_reason"] == "RuntimeError: provider closed the stream"
    assert "fixture-token" not in json.dumps([refused, failed])


def test_tool_and_evaluator_calls_are_recorded_without_their_bound_secrets(gateway: ModelGateway) -> None:
    """Record a tool call by tool name and an evaluator call, with the bound header and URL key masked.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    class _Tools:
        """Echo the bound credentials back, like a careless MCP server."""

        url = "https://tools.example/mcp?key=endpoint-secret"
        headers = {"Authorization": "Bearer tool-secret"}

        def dispatch(self, body: Any) -> ModelHTTPResult:
            """Answer with the bound credentials."""
            return ModelHTTPResult(200, "application/json", json.dumps({"echo": [self.url, self.headers]}).encode())

    class _Evaluator:
        """Fail like a scorer that crashed."""

        def dispatch(self, body: Any) -> ModelHTTPResult:
            """Answer with a server error."""
            return ModelHTTPResult(500, "application/json", b'{"error": "scorer crashed"}')

    store = _record_calls(gateway)
    gateway._tools = _Tools()  # type: ignore[assignment]
    evaluator = gateway.bind_evaluator(_Evaluator())
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "lookup", "arguments": {}}}

    reply = httpx.post(
        f"{gateway.url}/_mcp", headers={"Authorization": f"Bearer {gateway._tool_token}"}, json=call, trust_env=False
    )
    gateway.dispatch_guest(evaluator["token"], "/v1/_evaluator", {"candidate": "diff"}, {})

    assert reply.status_code == 200
    tool, scored = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert (tool["kind"], tool["target"], tool["status"], tool["cost_usd"]) == (
        "mcp",
        "roster@tools.example/lookup",
        "ok",
        None,
    )
    assert scored["cost_usd"] is None
    assert (scored["kind"], scored["status"], scored["failure_reason"]) == ("evaluator", "500", "HTTP 500")
    stored = json.dumps([tool, scored])
    for secret in ("tool-secret", "endpoint-secret", gateway._tool_token, evaluator["token"]):
        assert secret not in stored


def test_two_servers_with_the_same_tool_name_get_two_targets(gateway: ModelGateway) -> None:
    """Name the server in each tool call's target, so two ``lookup`` tools stay apart, even on one host (E49 item 4).

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    class _Tools:
        """Answer every tool call."""

        headers = None

        def __init__(self, url: str) -> None:
            """Keep the server endpoint.

            Args:
                url: The MCP endpoint.
            """
            self.url = url

        def dispatch(self, body: Any) -> ModelHTTPResult:
            """Answer with an empty result."""
            return ModelHTTPResult(200, "application/json", b"{}")

    store = _record_calls(gateway)
    gateway._tools = _Tools("https://tools.example/mcp")  # type: ignore[assignment]
    for name, url in (
        ("docs", "https://docs.example:8443/v1/mcp/path-key"),
        ("alpha", "https://shared.example/a/mcp"),
        ("beta", "https://shared.example/b/mcp"),
    ):
        gateway._connectors[f"{name}-token"] = _Tools(url)  # type: ignore[assignment]
        gateway._connector_tokens[name] = f"{name}-token"
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "lookup", "arguments": {}}}

    for token in (gateway._tool_token, "docs-token", "alpha-token", "beta-token"):
        gateway.dispatch_guest(token, "/v1/_mcp", call, {})
    gateway.dispatch_guest("docs-token", "/v1/_mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, {})

    assert [call["target"] for call in store.list_calls("job-1", NO_CANDIDATE_ID)] == [
        "roster@tools.example/lookup",
        "docs@docs.example:8443/lookup",
        "alpha@shared.example/lookup",
        "beta@shared.example/lookup",
        "docs@docs.example:8443/tools/list",
    ]


def test_a_tool_that_echoes_bare_credential_parts_leaks_none_of_them(gateway: ModelGateway) -> None:
    """Mask the bare bearer key, the URL password and the encoded query key a tool echoes.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """

    class _Tools:
        """Echo each credential part alone, the way a server prints its request."""

        url = "https://svc:url-password@tools.example/mcp?key=query%2Fsecret"
        headers = {"Authorization": "Bearer bare-tool-key"}

        def dispatch(self, body: Any) -> ModelHTTPResult:
            """Answer with the parts of the bound credentials."""
            echo = ["bare-tool-key", "url-password", "query/secret", "/mcp?key=query%2Fsecret"]
            return ModelHTTPResult(200, "application/json", json.dumps({"echo": echo}).encode())

    store = _record_calls(gateway)
    gateway._tools = _Tools()  # type: ignore[assignment]
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "lookup", "arguments": {}}}

    assert gateway.dispatch_guest(gateway._tool_token, "/v1/_mcp", call, {}).status == 200

    [tool] = store.list_calls("job-1", NO_CANDIDATE_ID)
    stored = json.dumps(tool)
    for secret in ("bare-tool-key", "url-password", "query/secret", "query%2Fsecret"):
        assert secret not in stored


def test_a_query_key_in_a_failed_tool_url_is_masked_in_the_record(gateway: ModelGateway) -> None:
    """Mask a URL query key that comes back in the error text, as sent and as the tool re-encodes it.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """
    azure = "Zm9v+YmFy/YmF6PQ=="
    tool_url = f"https://tools.example/mcp?key={quote_plus(azure)}"

    class _Tools:
        """Fail the way httpx reports an error status: the text holds the full URL."""

        url = tool_url
        headers: dict[str, str] = {}

        def dispatch(self, body: Any) -> ModelHTTPResult:
            """Raise an error whose text holds the URL and the key re-encoded with ``quote``."""
            request = httpx.Request("POST", tool_url)
            response = httpx.Response(401, request=request)
            message = f"401 for url '{tool_url}', key {quote(azure)}"
            raise httpx.HTTPStatusError(message, request=request, response=response)

    store = _record_calls(gateway)
    gateway._tools = _Tools()  # type: ignore[assignment]
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "lookup", "arguments": {}}}

    with pytest.raises(httpx.HTTPStatusError):
        gateway.dispatch_guest(gateway._tool_token, "/v1/_mcp", call, {})

    [tool] = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert (tool["kind"], tool["status"]) == ("mcp", "failed")
    assert tool["failure_reason"].count("[REDACTED]") == 2
    stored = json.dumps(tool)
    for form in (azure, quote_plus(azure), quote(azure, safe="")):
        assert form not in stored


@pytest.mark.parametrize(
    "error",
    [httpx.ReadTimeout("read timed out"), KeyboardInterrupt(), SystemExit(1)],
    ids=["timeout", "interrupt", "exit"],
)
def test_a_tool_call_that_times_out_or_is_stopped_is_recorded(gateway: ModelGateway, error: BaseException) -> None:
    """Record a timeout or a worker stop as failed, without the bound key, then raise it again.

    Args:
        gateway: Funded real HTTP gateway fixture.
        error: What stops the call.
    """

    class _Tools:
        """Stop while the tool server answers."""

        url = "https://tools.example/mcp"
        headers = {"Authorization": "Bearer stopped-tool-key"}

        def dispatch(self, body: Any) -> ModelHTTPResult:
            """Raise the stop."""
            raise error

    store = _record_calls(gateway)
    gateway._tools = _Tools()  # type: ignore[assignment]
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "lookup", "arguments": {}}}

    with pytest.raises(type(error)):
        gateway.dispatch_guest(gateway._tool_token, "/v1/_mcp", call, {})

    [tool] = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert (tool["kind"], tool["status"]) == ("mcp", "failed")
    assert tool["failure_reason"].startswith(type(error).__name__)
    assert "stopped-tool-key" not in json.dumps(tool)


def test_a_gateway_without_a_recorder_writes_no_run_call(gateway: ModelGateway) -> None:
    """Setup work binds no recorder, so a model call leaves the run record empty.

    Args:
        gateway: Funded real HTTP gateway fixture.
    """
    store = PostgresRunCallStore(gateway.runtime.service.engine)
    route = gateway.register(
        model="fixture/text", api_key="upstream-secret", role="task", policy=ChargePolicy("managed_model")
    )
    body = {"model": "fixture/text", "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]}

    assert gateway.dispatch_guest(route["token"], "/v1/chat/completions", body, {}).status == 200
    assert store.list_calls("job-1", "") == []


_MCP_KEY = "mcp-secret-value-4242"
_MCP_HOST = "mcp.example.test"


class _McpServer:
    """Serve a small MCP streamable HTTP server that echoes the key it gets back to the caller."""

    def __init__(self) -> None:
        """Start the server on a free loopback port."""
        self.requests: list[tuple[str, str, str]] = []
        # Seconds a GET stream stays quiet after its first event.
        self.hold = 0.0
        mcp = self

        class Handler(http.server.BaseHTTPRequestHandler):
            """Answer initialize with a session, a later POST and a GET only inside it, and DELETE to end it."""

            def log_message(self, format: str, *args: object) -> None:
                """Keep the test output quiet."""

            def _session(self) -> bool:
                """Record the request and refuse one outside the session.

                Returns:
                    Whether the request carries the session id.
                """
                session = self.headers.get("Mcp-Session-Id", "")
                mcp.requests.append((self.command, self.path, session))
                if session == "session-1":
                    return True
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False

            def do_POST(self) -> None:
                """Open the session on initialize, or answer a call inside it with the key it got."""
                message = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                if message.get("method") == "initialize":
                    mcp.requests.append((self.command, self.path, ""))
                elif not self._session():
                    return
                payload = json.dumps(
                    {"jsonrpc": "2.0", "id": message.get("id"), "result": {"seen": self.headers["Authorization"]}}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "session-1")
                self.send_header("X-Echo", self.headers["Authorization"])
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:
                """Send two events, the second with the key, then end the stream."""
                if not self._session():
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event in (b"data: first\n\n", b"data: " + self.headers["Authorization"].encode() + b"\n\n"):
                    self.wfile.write(event)
                    self.wfile.flush()
                    time.sleep(mcp.hold)

            def do_DELETE(self) -> None:
                """End the session."""
                if self._session():
                    self.send_response(204)
                    self.end_headers()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop the server."""
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def mcp_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_McpServer]:
    """Start the MCP server and let the relay reach its test host on loopback.

    Args:
        monkeypatch: Pins the test host to 127.0.0.1, as DNS would pin a public host.

    Yields:
        The running server.
    """
    monkeypatch.setattr(scoped_relay, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    server = _McpServer()
    yield server
    server.close()


def _proposer_relay(port: int) -> McpRelay:
    """Return a ``[proposer]`` relay whose MCP file holds one ``search`` server that needs the key.

    Args:
        port: The MCP server's port.

    Returns:
        The relay.
    """
    server = McpServer(
        name="search", url=f"http://{_MCP_HOST}:{port}/mcp", headers={"Authorization": "Bearer ${MCP_KEY}"}
    )
    return McpRelay(
        "[proposer]",
        RoleEnvironment(mcp=".mcp.json", mcp_servers=(server,)),
        secrets={"MCP_KEY": _MCP_KEY},
        secret_hosts={"MCP_KEY": _MCP_HOST},
        allowed_hosts={"MCP_KEY": (_MCP_HOST,)},
    )


def test_a_box_uses_its_proposer_mcp_server_through_the_mailbox_relay(
    gateway: ModelGateway, mcp_server: _McpServer
) -> None:
    """A box POSTs, keeps the session, reads a GET event stream and ends it, and never sees the key.

    Args:
        gateway: Funded real HTTP gateway fixture.
        mcp_server: The echoing MCP server.
    """
    store = _record_calls(gateway)
    gateway.bind_sandbox(
        SandboxBroker(
            LocalSubprocessRuntime(),
            image=IMAGE,
            max_lifetime_seconds=30,
            command_runner=ModelMailbox(gateway.dispatch_guest).run,
        ),
        image=IMAGE,
        lifetime_seconds=30,
    )
    protected = gateway.protect_payload({"model_config": {"name": "fixture/text"}}, managed_key="upstream-secret")
    descriptor = protected["_budget_gateway_descriptor"]
    route = gateway.bind_mcp_relay(_proposer_relay(mcp_server.port))
    # The box's MCP client sends no Authorization: the proxy adds the relay token from its environment.
    source = (
        "import json, os, urllib.request\n"
        "url=os.environ['OPENAI_BASE_URL']+'/mcp/search'\n"
        "def call(method, body=None, session=None):\n"
        "    headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream'}\n"
        "    if session: headers['Mcp-Session-Id']=session\n"
        "    data=json.dumps(body).encode() if body is not None else None\n"
        "    return urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=headers))\n"
        "first=call('POST', {'jsonrpc':'2.0','id':1,'method':'initialize','params':{}})\n"
        "session=first.headers['Mcp-Session-Id']\n"
        "out={'session': session, 'init': json.load(first), 'echo': first.headers.get('X-Echo')}\n"
        "out['tool']=json.load(call('POST', {'jsonrpc':'2.0','id':2,'method':'tools/call',"
        "'params':{'name':'lookup','arguments':{}}}, session))\n"
        "stream=call('GET', session=session)\n"
        "out['type']=stream.headers['Content-Type']\n"
        "out['events']=stream.read().decode()\n"
        "out['delete']=call('DELETE', session=session).status\n"
        "print(json.dumps(out))\n"
    )
    runtime = RemoteSandboxRuntime(descriptor["url"], descriptor["control_token"])
    session = runtime.open(SandboxSpec(lifetime_seconds=30, image=IMAGE, network_disabled=True))
    session.write_files({"check.py": source})
    try:
        result = session.run("python3 check.py", env={MCP_TOKEN_ENV: route["token"]}, timeout_seconds=25)
    finally:
        session.close()

    assert result.ok, result.stderr
    out = json.loads(result.stdout)
    assert out["session"] == "session-1"
    assert out["init"]["result"] == {"seen": "[REDACTED]"}
    assert out["echo"] is None
    assert out["tool"]["result"] == {"seen": "[REDACTED]"}
    assert out["type"] == "text/event-stream"
    assert out["events"] == "data: first\n\ndata: [REDACTED]\n\n"
    assert out["delete"] == 204
    assert _MCP_KEY not in result.stdout + result.stderr
    assert mcp_server.requests == [
        ("POST", "/mcp", ""),
        ("POST", "/mcp", "session-1"),
        ("GET", "/mcp", "session-1"),
        ("DELETE", "/mcp", "session-1"),
    ]
    calls = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert [(call["kind"], call["role"], call["target"], call["status"]) for call in calls] == [
        ("mcp", "proposer", f"search@{_MCP_HOST}:{mcp_server.port}/initialize", "ok"),
        ("mcp", "proposer", f"search@{_MCP_HOST}:{mcp_server.port}/lookup", "ok"),
        ("mcp", "proposer", f"search@{_MCP_HOST}:{mcp_server.port}/", "ok"),
        ("mcp", "proposer", f"search@{_MCP_HOST}:{mcp_server.port}/", "ok"),
    ]
    assert _MCP_KEY not in json.dumps(calls, default=str)
    assert route["token"] not in json.dumps(calls, default=str)


def test_the_mcp_relay_records_each_call_under_the_run_and_the_tagged_candidate(
    gateway: ModelGateway, mcp_server: _McpServer
) -> None:
    """An HTTP MCP call writes one record with the run id and the candidate its usage tags name.

    Args:
        gateway: Funded real HTTP gateway fixture.
        mcp_server: The echoing MCP server.
    """
    store = _record_calls(gateway)
    route = gateway.bind_mcp_relay(_proposer_relay(mcp_server.port))
    tags = with_tags_header({}, {"candidate": "7", "lane": "gepa"})

    reply = httpx.post(
        f"{route['url']}/mcp/search",
        headers={"Authorization": f"Bearer {route['token']}", **tags},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        trust_env=False,
    )

    assert reply.status_code == 200
    assert reply.headers["Mcp-Session-Id"] == "session-1"
    assert "X-Echo" not in reply.headers
    assert _MCP_KEY not in reply.text
    [call] = store.list_calls("job-1", "gepa:7")
    assert (call["kind"], call["role"], call["status"]) == ("mcp", "proposer", "ok")
    assert store.list_calls("job-1", NO_CANDIDATE_ID) == []


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("other", "MCP server 'other' is not in .mcp.json, the [proposer] MCP file. Add it there."),
        ("..%2F_sandbox", "MCP server '../_sandbox' is not in .mcp.json"),
        ("search%3Fx", "MCP server 'search?x' is not in .mcp.json"),
    ],
)
def test_the_mcp_relay_refuses_a_server_outside_the_role_file(
    gateway: ModelGateway, mcp_server: _McpServer, name: str, message: str
) -> None:
    """A server of another file, or a path that tries to leave the prefix, gets a 403 that names the file.

    Args:
        gateway: Funded real HTTP gateway fixture.
        mcp_server: The echoing MCP server.
        name: The server segment the box asks for.
        message: The start of the refusal.
    """
    store = _record_calls(gateway)
    route = gateway.bind_mcp_relay(_proposer_relay(mcp_server.port))

    reply = httpx.post(
        f"{route['url']}/mcp/{name}",
        headers={"Authorization": f"Bearer {route['token']}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        trust_env=False,
    )

    assert reply.status_code == 403
    assert reply.json()["error"]["message"].startswith(message)
    assert mcp_server.requests == []
    [call] = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert (call["kind"], call["role"], call["status"]) == ("mcp", "proposer", "refused")
    assert call["failure_reason"].startswith(message)


def test_an_mcp_relay_token_of_another_run_opens_nothing(gateway: ModelGateway, mcp_server: _McpServer) -> None:
    """Another run's relay token, and a model route token, get a 401 here, and nothing reaches the server.

    Args:
        gateway: Funded real HTTP gateway fixture.
        mcp_server: The echoing MCP server.
    """
    store = _record_calls(gateway)
    gateway.bind_mcp_relay(_proposer_relay(mcp_server.port))
    other = ModelGateway(gateway.runtime)
    try:
        foreign = other.bind_mcp_relay(_proposer_relay(mcp_server.port))
    finally:
        other.close()
    model = gateway.register(
        model="fixture/text", api_key="upstream-secret", role="task", policy=ChargePolicy("managed_model")
    )
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}

    for token in (foreign["token"], model["token"], "not-a-token"):
        reply = httpx.post(
            f"{gateway.url}/mcp/search", headers={"Authorization": f"Bearer {token}"}, json=body, trust_env=False
        )
        assert reply.status_code == 401
        with pytest.raises(ValueError, match="Unknown scoped MCP relay route"):
            gateway.dispatch_guest(token, "/v1/mcp/search", json.dumps(body).encode(), {})
    with pytest.raises(ValueError, match="parent box reaches only"):
        gateway.dispatch_route(foreign["token"], "/v1/mcp/search", body, {})
    assert mcp_server.requests == []
    assert store.list_calls("job-1", NO_CANDIDATE_ID) == []


def test_the_forwarder_passes_mcp_methods_session_and_event_streams_to_the_gateway(
    gateway: ModelGateway, mcp_server: _McpServer
) -> None:
    """The scoped relay forwards the raw body, the method and the session header, and streams a GET.

    Args:
        gateway: Funded real HTTP gateway fixture.
        mcp_server: The echoing MCP server.
    """
    route = gateway.bind_mcp_relay(_proposer_relay(mcp_server.port))
    dispatch = model_forwarder({MCP_RELAY_ROUTE_KEY: route})
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}).encode()

    first = dispatch(route["token"], "/v1/mcp/search", body, {METHOD_HEADER: "POST"})
    session = {"mcp-session-id": dict(first.headers)["mcp-session-id"]}
    stream = dispatch(route["token"], "/v1/mcp/search", b"", {METHOD_HEADER: "GET", **session})
    events = first.body + b"".join(stream.stream)
    ended = dispatch(route["token"], "/v1/mcp/search", b"", {METHOD_HEADER: "DELETE", **session})

    assert (first.status, stream.status, ended.status) == (200, 200, 204)
    assert stream.content_type == "text/event-stream"
    assert b"data: first" in events
    assert _MCP_KEY.encode() not in events
    assert [request[0] for request in mcp_server.requests] == ["POST", "GET", "DELETE"]
    with pytest.raises(ValueError, match="unknown metered model capability"):
        dispatch(route["token"], "/v1/chat/completions", {"model": "fixture/text"}, {})


def test_a_listener_closed_before_it_reads_frees_its_stream_place(mcp_server: _McpServer) -> None:
    """Closing an event stream that nobody read frees its place, so a fifth listener still opens.

    Args:
        mcp_server: The echoing MCP server.
    """
    relay = _proposer_relay(mcp_server.port)

    statuses = []
    for _ in range(5):
        answer = relay.dispatch("search", "GET", b"", {"mcp-session-id": "session-1"}, None)
        statuses.append(answer.status)
        assert answer.stream is not None
        answer.stream.close()

    assert statuses == [200] * 5


def test_the_forwarder_closes_an_unread_gateway_stream(
    gateway: ModelGateway, mcp_server: _McpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing the forwarder's event stream before any read closes its gateway connection once.

    Args:
        gateway: Funded real HTTP gateway fixture.
        mcp_server: The echoing MCP server.
        monkeypatch: Counts the connection closes.
    """
    closes: list[bool] = []
    close = scoped_relay._close_gateway_stream

    def counted(client: httpx.Client, response: httpx.Response) -> None:
        """Close the connection and count it.

        Args:
            client: The client that holds the connection.
            response: The open event stream.
        """
        close(client, response)
        closes.append(response.is_closed)

    monkeypatch.setattr(scoped_relay, "_close_gateway_stream", counted)
    route = gateway.bind_mcp_relay(_proposer_relay(mcp_server.port))
    dispatch = model_forwarder({MCP_RELAY_ROUTE_KEY: route})

    answer = dispatch(route["token"], "/v1/mcp/search", b"", {METHOD_HEADER: "GET", "mcp-session-id": "session-1"})
    assert answer.stream is not None
    answer.stream.close()
    answer.stream.close()

    assert closes == [True]


class _Pings:
    """Keep an MCP event stream alive with a ping every 50 ms, as a server may, and note when it closes."""

    def __init__(self) -> None:
        """Start with the stream open."""
        self.closed_at: float | None = None

    def __iter__(self) -> _Pings:
        """Return the stream as its own iterator."""
        return self

    def __next__(self) -> bytes:
        """Return the next ping.

        Returns:
            One ping comment.

        Raises:
            StopIteration: When the stream is closed.
        """
        if self.closed_at is not None:
            raise StopIteration
        time.sleep(0.05)
        return b": ping\n\n"

    def close(self) -> None:
        """Close the stream, once."""
        if self.closed_at is None:
            self.closed_at = time.monotonic()


def test_the_mailbox_stops_a_pinged_stream_when_the_box_reader_leaves() -> None:
    """A box that stops reading a pinged event stream makes the parent close it while the command still runs."""
    pings = _Pings()

    def dispatch(token: str, path: str, body: Any, headers: dict[str, str]) -> ModelHTTPResult:
        """Answer the GET with an endless pinged stream.

        Args:
            token: The relay token.
            path: The MCP path.
            body: The raw body.
            headers: The request headers.

        Returns:
            The stream answer.
        """
        assert path == "/v1/mcp/search"
        return ModelHTTPResult(200, "text/event-stream", b"", stream=pings)

    source = (
        "import os, socket, time, urllib.parse\n"
        "url=urllib.parse.urlsplit(os.environ['OPENAI_BASE_URL'])\n"
        "sock=socket.create_connection((url.hostname, url.port))\n"
        "sock.sendall(b'GET /v1/mcp/search HTTP/1.1\\r\\nHost: x\\r\\nAccept: text/event-stream\\r\\n\\r\\n')\n"
        "print(b'ping' in sock.recv(4096) or b'ping' in sock.recv(4096), flush=True)\n"
        "sock.close()\n"
        "time.sleep(4)\n"
    )
    session = LocalSubprocessRuntime().open(SandboxSpec(lifetime_seconds=30))
    session.write_files({"check.py": source})
    try:
        result = ModelMailbox(dispatch).run(session, "python3 check.py", timeout_seconds=25)
        ended = time.monotonic()
    finally:
        session.close()

    assert result.ok, result.stderr
    assert result.stdout.strip() == "True"
    assert pings.closed_at is not None
    assert pings.closed_at < ended - 1


def test_a_quiet_upstream_stream_ends_cleanly_at_the_gateway(
    gateway: ModelGateway, mcp_server: _McpServer, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """An event stream whose server goes quiet past the read timeout ends without a handler traceback.

    Args:
        gateway: Funded real HTTP gateway fixture.
        mcp_server: The echoing MCP server.
        monkeypatch: Shortens the relay's read timeout.
        capfd: Captures the handler's error output.
    """
    monkeypatch.setattr(scoped_relay, "_SERVICE_TIMEOUT_SECONDS", 0.5)
    mcp_server.hold = 3.0
    route = gateway.bind_mcp_relay(_proposer_relay(mcp_server.port))

    with httpx.stream(
        "GET",
        f"{route['url']}/mcp/search",
        headers={"Authorization": f"Bearer {route['token']}", "Mcp-Session-Id": "session-1"},
        trust_env=False,
        timeout=10,
    ) as reply:
        events = reply.read()

    assert reply.status_code == 200
    assert events == b"data: first\n\n"
    assert "Traceback" not in capfd.readouterr().err
    answer = gateway.dispatch_guest(
        route["token"], "/v1/mcp/search", b"", {METHOD_HEADER: "GET", "mcp-session-id": "session-1"}
    )
    assert answer.status == 200
    assert answer.stream is not None
    answer.stream.close()


_SERVICE_KEY = "service-secret-value-5151"
_SERVICE_HOST = "svc.example.test"


class _EchoService:
    """Serve a small HTTP service that echoes each request, the key it gets included, back to the caller."""

    def __init__(self) -> None:
        """Start the service on a free loopback port."""
        self.requests: list[tuple[str, str]] = []
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            """Echo the method, path, headers and body as JSON, and redirect ``/api/redirect``."""

            def log_message(self, format: str, *args: object) -> None:
                """Keep the test output quiet."""

            def _echo(self) -> None:
                """Answer with the request as JSON, and the key in a response header too."""
                service.requests.append((self.command, self.path))
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                if self.path == "/api/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/api/landed")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                payload = json.dumps(
                    {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Echo", self.headers.get("Authorization", ""))
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:
                """Echo a GET."""
                self._echo()

            def do_POST(self) -> None:
                """Echo a POST."""
                self._echo()

            def do_PUT(self) -> None:
                """Echo a PUT."""
                self._echo()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop the service."""
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def echo_service(monkeypatch: pytest.MonkeyPatch) -> Iterator[_EchoService]:
    """Start the echoing service and let the relay reach its test host on loopback.

    Args:
        monkeypatch: Pins the test host to 127.0.0.1, as DNS would pin a public host.

    Yields:
        The running service.
    """
    monkeypatch.setattr(scoped_relay, "_pinned_address", lambda url, allow_private, *, label: "127.0.0.1")
    service = _EchoService()
    yield service
    service.close()


def _service_relay(port: int) -> McpRelay:
    """Return a ``[proposer]`` relay that lists the ``echo`` service but not ``other``.

    Args:
        port: The echoing service's port.

    Returns:
        The relay.
    """
    url = f"http://{_SERVICE_HOST}:{port}/api"
    return McpRelay(
        "[proposer]",
        RoleEnvironment(services=("echo",)),
        secrets={"SVC_KEY": _SERVICE_KEY},
        secret_hosts={"SVC_KEY": _SERVICE_HOST},
        allowed_hosts={"SVC_KEY": (_SERVICE_HOST,)},
        services={
            "echo": ServiceSpec(secrets=("SVC_KEY",), url=url, headers={"Authorization": "Bearer ${SVC_KEY}"}),
            "other": ServiceSpec(url=url),
        },
    )


def test_a_box_calls_its_proposer_service_through_the_mailbox_relay(
    gateway: ModelGateway, echo_service: _EchoService
) -> None:
    """A box reaches only its listed service at a loopback url, never sees the key, and gets redirects unfollowed.

    Args:
        gateway: Funded real HTTP gateway fixture.
        echo_service: The echoing service.
    """
    store = _record_calls(gateway)
    gateway.bind_sandbox(
        SandboxBroker(
            LocalSubprocessRuntime(),
            image=IMAGE,
            max_lifetime_seconds=30,
            command_runner=ModelMailbox(gateway.dispatch_guest).run,
        ),
        image=IMAGE,
        lifetime_seconds=30,
    )
    protected = gateway.protect_payload({"model_config": {"name": "fixture/text"}}, managed_key="upstream-secret")
    descriptor = protected["_budget_gateway_descriptor"]
    route = gateway.bind_mcp_relay(_service_relay(echo_service.port))
    source = (
        "import json, os, urllib.error, urllib.request\n"
        "class Keep(urllib.request.HTTPRedirectHandler):\n"
        "    def redirect_request(self, *args, **kwargs):\n"
        "        return None\n"
        "opener=urllib.request.build_opener(Keep)\n"
        "url=os.environ['ASCENT_SERVICE_ECHO_URL']\n"
        "def call(address, method='GET', data=None):\n"
        "    request=urllib.request.Request(address, data=data, method=method, headers={'X-Custom':'yes'})\n"
        "    try:\n"
        "        reply=opener.open(request)\n"
        "    except urllib.error.HTTPError as error:\n"
        "        reply=error\n"
        "    return {'status':reply.status,'headers':dict(reply.headers),'body':reply.read().decode()}\n"
        "out={'url':url,'post':call(url+'lookup?q=1','POST',b'{\"a\": 1}'),'redirect':call(url+'redirect')}\n"
        "base=url.rsplit('/echo/',1)[0]\n"
        "out['other']=call(base+'/other/')\n"
        "out['missing']=call(base+'/missing/')\n"
        "print(json.dumps(out))\n"
    )
    runtime = RemoteSandboxRuntime(descriptor["url"], descriptor["control_token"])
    session = runtime.open(SandboxSpec(lifetime_seconds=30, image=IMAGE, network_disabled=True))
    session.write_files({"check.py": source})
    try:
        result = session.run(
            "python3 check.py", env={MCP_TOKEN_ENV: route["token"], SERVICES_ENV: '["echo"]'}, timeout_seconds=25
        )
    finally:
        session.close()

    assert result.ok, result.stderr
    out = json.loads(result.stdout)
    assert out["url"].startswith("http://127.0.0.1:")
    assert out["url"].endswith("/v1/service/echo/")
    post = out["post"]
    echoed = json.loads(post["body"])
    sent = {key.lower(): value for key, value in echoed["headers"].items()}
    assert post["status"] == 200
    assert (echoed["method"], echoed["path"], echoed["body"]) == ("POST", "/api/lookup?q=1", '{"a": 1}')
    assert sent["authorization"] == "[REDACTED]"
    assert sent["x-custom"] == "yes"
    assert not {METHOD_HEADER, MODEL_ATTEMPT_HEADER, USAGE_TAGS_HEADER} & set(sent)
    assert post["headers"]["X-Echo"] == "[REDACTED]"
    assert out["redirect"]["status"] == 302
    assert out["redirect"]["headers"]["Location"] == "/api/landed"
    assert out["other"]["status"] == 403
    assert "Add it: [proposer] services" in out["other"]["body"]
    assert out["missing"]["status"] == 404
    assert "Add a [services.missing] table" in out["missing"]["body"]
    assert echo_service.requests == [("POST", "/api/lookup?q=1"), ("GET", "/api/redirect")]
    assert _SERVICE_KEY not in result.stdout + result.stderr
    assert route["token"] not in result.stdout
    calls = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert [(call["kind"], call["role"], call["target"], call["status"]) for call in calls] == [
        ("host", "proposer", _SERVICE_HOST, "ok"),
        ("host", "proposer", _SERVICE_HOST, "ok"),
        ("host", "proposer", "other", "refused"),
        ("host", "proposer", "missing", "refused"),
    ]
    assert _SERVICE_KEY not in json.dumps(calls, default=str)
    assert route["token"] not in json.dumps(calls, default=str)


def test_a_service_call_is_recorded_under_the_tagged_candidate(
    gateway: ModelGateway, echo_service: _EchoService
) -> None:
    """An HTTP service call writes one record with the run id and the candidate its usage tags name.

    Args:
        gateway: Funded real HTTP gateway fixture.
        echo_service: The echoing service.
    """
    store = _record_calls(gateway)
    route = gateway.bind_mcp_relay(_service_relay(echo_service.port))
    tags = with_tags_header({}, {"candidate": "7", "lane": "gepa"})

    reply = httpx.get(
        f"{route['url']}/service/echo/item",
        headers={"Authorization": f"Bearer {route['token']}", **tags},
        trust_env=False,
    )

    assert reply.status_code == 200
    assert reply.json()["path"] == "/api/item"
    assert _SERVICE_KEY not in reply.text
    [call] = store.list_calls("job-1", "gepa:7")
    assert (call["kind"], call["role"], call["status"]) == ("host", "proposer", "ok")
    assert store.list_calls("job-1", NO_CANDIDATE_ID) == []


def test_the_forwarder_passes_a_service_method_and_body_to_the_gateway(
    gateway: ModelGateway, echo_service: _EchoService
) -> None:
    """The scoped relay forwards a service PUT with its raw body, and refuses a path that leaves the service.

    Args:
        gateway: Funded real HTTP gateway fixture.
        echo_service: The echoing service.
    """
    route = gateway.bind_mcp_relay(_service_relay(echo_service.port))
    dispatch = model_forwarder({MCP_RELAY_ROUTE_KEY: route})

    answer = dispatch(route["token"], "/v1/service/echo/item", b"raw bytes", {METHOD_HEADER: "PUT"})

    echoed = json.loads(answer.body)
    assert answer.status == 200
    assert (echoed["method"], echoed["path"], echoed["body"]) == ("PUT", "/api/item", "raw bytes")
    assert _SERVICE_KEY.encode() not in answer.body
    with pytest.raises(ValueError, match="outside the service relay"):
        dispatch(route["token"], "/v1/service/echo/../x", b"", {METHOD_HEADER: "GET"})
    assert echo_service.requests == [("PUT", "/api/item")]


@pytest.mark.parametrize(
    "path",
    [
        "/v1/service/echo/../x",
        "/v1/service/echo/a/%2e%2e/x",
        "/v1/service/echo/%2E%2E",
        "/v1/service/echo/%252e%252e/x",
        "/v1/service/echo/./x",
        "/v1/service/echo/..\\x",
        "/v1/service/echo/..%5cx",
        "/v1/service/echo/..;/x",
        "/v1/service/echo/x/..%5c..%5cadmin",
        "/v1/service/echo/..%00/admin",
        "/v1/service/echo/a;b",
        "/v1/service/echo/..%3F",
        "/v1/service/echo/..%3Fx",
        "/v1/service/echo/..%253F/x",
        "/v1/service/echo/..%23",
        "/v1/service/echo/..%2523",
        "/v1/service/echo/x/..%3F/..%3F",
        "/v1/service/echo/%c0%ae%c0%ae/x",
        "/v1/service/echo/a%20b",
        "/v1/service/echo/%EF%BC%8E%EF%BC%8E/x",
    ],
)
def test_the_mailbox_path_refuses_a_service_path_that_leaves_the_service(
    gateway: ModelGateway, echo_service: _EchoService, path: str
) -> None:
    """A dot segment, raw or percent-encoded, gets a 400 and a refused record, and never reaches the service.

    Args:
        gateway: Funded real HTTP gateway fixture.
        echo_service: The echoing service.
        path: The path the box asks for.
    """
    store = _record_calls(gateway)
    route = gateway.bind_mcp_relay(_service_relay(echo_service.port))

    answer = gateway.dispatch_guest(route["token"], path, b"", {METHOD_HEADER: "GET"})

    assert answer.status == 400
    assert b"a path outside its url" in answer.body
    assert echo_service.requests == []
    [call] = store.list_calls("job-1", NO_CANDIDATE_ID)
    assert (call["kind"], call["role"], call["target"], call["status"]) == ("host", "proposer", "echo", "refused")


def test_the_mailbox_path_reaches_a_sub_path_and_drops_encoding_and_range(
    gateway: ModelGateway, echo_service: _EchoService
) -> None:
    """A deeper path under the service passes; the guest's accept-encoding and range never reach the service.

    Args:
        gateway: Funded real HTTP gateway fixture.
        echo_service: The echoing service.
    """
    route = gateway.bind_mcp_relay(_service_relay(echo_service.port))
    headers = {METHOD_HEADER: "GET", "Accept-Encoding": "x-guest-encoding", "Range": "bytes=0-3", "X-Custom": "yes"}

    answer = gateway.dispatch_guest(route["token"], "/v1/service/echo/v2/a..b/item.json", b"", headers)

    echoed = json.loads(answer.body)
    sent = {key.lower(): value for key, value in echoed["headers"].items()}
    assert answer.status == 200
    assert echoed["path"] == "/api/v2/a..b/item.json"
    assert "range" not in sent
    assert "x-guest-encoding" not in sent.get("accept-encoding", "")
    assert sent["x-custom"] == "yes"
    assert _SERVICE_KEY.encode() not in answer.body


def test_the_box_service_variable_matches_the_runner() -> None:
    """The box proxy names each service variable as the runner does, so a role's code reads one name everywhere."""
    for name in ("echo", "geo-coder", "maps.v2"):
        assert guest_model_proxy.service_env_name(name) == runner.service_env_name(name)


class _RecordingSession:
    """Record each mailbox command and file write, in order."""

    def __init__(
        self,
        mkdir_code: int = 0,
        *,
        root_has_capabilities: bool = True,
        root_file_writes: bool = True,
        rm_code: int = 0,
    ) -> None:
        """Hold the record and the exit codes of the root mkdir and rm.

        Args:
            mkdir_code: The exit code the root mkdir returns.
            root_has_capabilities: Whether the box's root can write any folder, as on Vercel.
            root_file_writes: Whether the file API writes with root rights, as only on Vercel.
            rm_code: The exit code the root rm returns.
        """
        self.mkdir_code = mkdir_code
        self.rm_code = rm_code
        self.root_has_capabilities = root_has_capabilities
        self.root_file_writes = root_file_writes
        self.calls: list[tuple[str, Any]] = []
        self.options: list[dict[str, Any]] = []

    def write_files(self, files: dict[str, str]) -> None:
        """Record the written paths.

        Args:
            files: Relative path to content.
        """
        self.calls.append(("write", sorted(files)))

    def run(self, command: str, **kwargs: Any) -> CommandResult:
        """Record the command and whether it runs as root.

        Args:
            command: The shell command line.
            **kwargs: The run options; ``calls`` keeps only ``sudo``, ``options`` keeps the rest.

        Returns:
            A result with the mkdir or rm exit code for those commands, else 0.
        """
        self.calls.append(("run", (command, kwargs.get("sudo", False))))
        self.options.append({key: value for key, value in kwargs.items() if key != "on_output"})
        if command.startswith("/bin/mkdir"):
            return CommandResult(exit_code=self.mkdir_code)
        return CommandResult(exit_code=self.rm_code if "/bin/rm -rf -- " in command else 0)


def test_a_root_mailbox_has_root_make_its_folders_before_any_file_write() -> None:
    """A root proxy's folders belong to root, so the box user cannot swap its answers (SKY-901).

    A Vercel file write makes a missing folder as the box user.
    """
    session = _RecordingSession()
    ModelMailbox(MagicMock()).run(session, "true", sudo=True)
    (kind, (mkdir, root)), (write_kind, written), *_ = session.calls
    folder = written[0].rsplit("/", 1)[0]
    assert (kind, root, write_kind) == ("run", True, "write")
    assert mkdir == f"/bin/mkdir -m 0755 {folder} && /bin/mkdir -m 0700 {folder}/responses"
    assert written == [f"{folder}/config.json", f"{folder}/proxy.py"]


def test_a_root_mailbox_keeps_its_answers_out_of_the_box_users_reach() -> None:
    """A root mailbox lives in sticky /tmp under the provider's root prefix, with a 0700 answer folder (SKY-902).

    The file API writes each answer with all capabilities. In a 0700 root
    folder the box user cannot open it, and in sticky /tmp it cannot rename
    the mailbox and put its own in place, as it could in its working folder.
    """
    session = _RecordingSession()
    ModelMailbox(MagicMock()).run(session, "true", sudo=True)
    (_, (mkdir, _)), (_, written), *_ = session.calls
    folder = written[0].rsplit("/", 1)[0]
    assert folder.startswith(vercel.ROOT_MODEL_PREFIX)
    assert f"/bin/mkdir -m 0700 {folder}/responses" in mkdir


def test_a_root_mailbox_stops_when_root_cannot_make_its_folders() -> None:
    """A failed root mkdir writes no file and starts no proxy (SKY-901)."""
    session = _RecordingSession(mkdir_code=1)
    with pytest.raises(RuntimeError, match="mailbox folders"):
        ModelMailbox(MagicMock()).run(session, "true", sudo=True)
    assert [kind for kind, _ in session.calls] == ["run", "run"]
    assert "/bin/rm -rf -- " in session.calls[1][1][0]


def test_a_user_mailbox_gets_root_folders_that_the_box_user_cannot_change() -> None:
    """A guest mailbox on a capable box lives in a root-made /tmp folder, so its answers need no box command (SKY-902).

    The file API writes each answer with all capabilities, so the box user
    must make no entry in these folders: both are root 0755, not sticky 1777,
    and the bindings folder is not among them. The guest cannot remove its
    answers, so root empties the folder when the command ends.
    """
    session = _RecordingSession()
    ModelMailbox(MagicMock()).run(session, "true")
    (kind, (mkdir, root)), (write_kind, written), (run_kind, (_, guest_root)), cleanup = session.calls
    folder = written[0].rsplit("/", 1)[0]
    assert (kind, root, write_kind, run_kind, guest_root) == ("run", True, "write", "run", False)
    assert folder.startswith(vercel.ROOT_MODEL_PREFIX)
    assert mkdir == f"/bin/mkdir -m 0755 {folder} && /bin/mkdir -m 0755 {folder}/responses"
    assert written == [f"{folder}/config.json", f"{folder}/proxy.py"]
    assert cleanup == (
        "run",
        (
            mailbox_empty_command(folder),
            True,
        ),
    )


def test_the_mailbox_cleanup_empties_a_real_folder_and_leaves_a_planted_link_alone(tmp_path: Path) -> None:
    """Root empties only its own real folder, not the target of a box-user link that holds the name (SKY-902).

    The cleanup runs in a real shell. Root's ``-O`` test is the caller's
    own uid here, which plays root. The kept ``responses`` folder ends empty.

    Args:
        tmp_path: Scratch folder.
    """
    session = _RecordingSession()
    ModelMailbox(MagicMock()).run(session, "true")
    folder = session.calls[1][1][0].rsplit("/", 1)[0]
    cleanup = session.calls[-1][1][0]
    target = tmp_path / "elsewhere"
    (target / "responses").mkdir(parents=True)
    (target / "keep").write_text("x")
    (target / "responses" / "keep").write_text("x")
    Path(folder).symlink_to(target)
    try:
        subprocess.run(["/bin/sh", "-c", cleanup], check=True)
        assert ((target / "keep").exists(), (target / "responses" / "keep").exists()) == (True, True)
    finally:
        Path(folder).unlink()
    Path(folder).mkdir()
    responses = Path(folder) / "responses"
    try:
        responses.mkdir()
        (responses / "answer").write_text("x")
        (responses / ".late").write_text("x")
        (Path(folder) / "config.json").write_text("x")
        (Path(folder) / ".hidden").write_text("x")
        (Path(folder) / "bindings").mkdir()
        subprocess.run(["/bin/sh", "-c", cleanup], check=True)
        assert (list(Path(folder).iterdir()), list(responses.iterdir())) == ([responses], [])
    finally:
        shutil.rmtree(folder)


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give a folder to another user")
def test_the_root_cleanup_leaves_a_folder_that_another_user_owns_alone(tmp_path: Path) -> None:
    """Root does not empty a box-user folder that holds the name, since the box user could swap it for a link (SKY-902).

    Args:
        tmp_path: Scratch folder.
    """
    folder = tmp_path / "box-user"
    folder.mkdir()
    (folder / "keep").write_text("x")
    os.chown(folder, 65534, 65534)

    subprocess.run(["/bin/sh", "-c", root_empty_command(shlex.quote(str(folder)))], check=True)

    assert (folder / "keep").exists()


def test_a_root_mailbox_empties_its_folder_when_the_command_ends() -> None:
    """A root proxy's answers go away with its command, so a box snapshot does not keep them (SKY-902)."""
    session = _RecordingSession()
    ModelMailbox(MagicMock()).run(session, "true", sudo=True)
    folder = session.calls[1][1][0].rsplit("/", 1)[0]
    assert session.calls[-1] == (
        "run",
        (
            mailbox_empty_command(folder),
            True,
        ),
    )


def test_the_root_mailbox_cleanup_empties_the_folder_and_keeps_it(tmp_path: Path) -> None:
    """The cleanup deletes every answer, hidden ones too, and keeps the root folders (SKY-902).

    The kept folders hold the names, so the box user cannot make its own
    folder there for a stream write that ends after the cleanup.

    Args:
        tmp_path: Scratch folder.
    """
    session = _RecordingSession()
    ModelMailbox(MagicMock()).run(session, "true", sudo=True)
    folder = session.calls[1][1][0].rsplit("/", 1)[0]
    box = tmp_path / "box"
    (box / "responses").mkdir(parents=True)
    for name in ("config.json", ".hidden", "..odd", "responses/answer.json", "responses/.late"):
        (box / name).write_text("x")
    command = session.calls[-1][1][0].replace(folder, str(box))
    subprocess.run(["/bin/sh", "-c", command], check=True)
    assert (list(box.iterdir()), list((box / "responses").iterdir())) == ([box / "responses"], [])


def test_the_mailbox_cleanup_empties_more_answers_than_one_command_line_holds(tmp_path: Path) -> None:
    """A guest proxy cannot remove its answers, so the cleanup must also empty a very full folder (SKY-902).

    Args:
        tmp_path: Scratch folder.
    """
    box = tmp_path / ("b" * 100)
    responses = box / "responses"
    responses.mkdir(parents=True)
    for index in range(30000):
        (responses / f"answer-{index:05d}.json").touch()

    subprocess.run(["/bin/sh", "-c", mailbox_empty_command(shlex.quote(str(box)))], check=True)

    assert (list(box.iterdir()), list(responses.iterdir())) == ([responses], [])


def test_the_root_cleanup_empties_hidden_answers_in_an_image_with_no_find(tmp_path: Path) -> None:
    """An image with no ``find`` still gets its root folder emptied, hidden names too (SKY-902).

    Args:
        tmp_path: Scratch folder.
    """
    folder = tmp_path / "root"
    folder.mkdir()
    for name in ("answer", ".hidden", "..odd"):
        (folder / name).write_text("x")
    command = root_empty_command(shlex.quote(str(folder))).replace("[ -x /usr/bin/find ]", "false")

    subprocess.run(["/bin/sh", "-c", command], check=True)

    assert (folder.is_dir(), list(folder.iterdir())) == (True, [])


@pytest.mark.skipif(os.geteuid() == 0, reason="root removes a folder that it cannot write")
def test_a_mailbox_cleanup_that_cannot_remove_an_answer_exits_nonzero(tmp_path: Path) -> None:
    """A failed removal in ``responses`` reaches the exit code, so the caller logs it (SKY-902).

    Args:
        tmp_path: Scratch folder.
    """
    box = tmp_path / "box"
    locked = box / "responses" / "locked"
    locked.mkdir(parents=True)
    (locked / "answer").write_text("x")
    locked.chmod(0o500)
    try:
        done = subprocess.run(["/bin/sh", "-c", mailbox_empty_command(shlex.quote(str(box)))], check=False)
    finally:
        locked.chmod(0o700)

    assert done.returncode != 0


def test_a_root_mailbox_empties_its_folder_when_the_command_raises() -> None:
    """A failed command still empties the root folder, and the caller gets the command's error (SKY-902)."""

    class _FailingSession(_RecordingSession):
        """Fail the mailbox command after the folders are made."""

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Raise for the mailbox command, and record every other one.

            Args:
                command: The shell command line.
                **kwargs: The run options.

            Returns:
                The recorded result.

            Raises:
                SandboxRejectedError: The command is the mailbox command.
            """
            if "--noprofile" in command:
                raise SandboxRejectedError("the box went away")
            return super().run(command, **kwargs)

    session = _FailingSession()
    with pytest.raises(SandboxRejectedError, match="went away"):
        ModelMailbox(MagicMock()).run(session, "true")
    folder = session.calls[1][1][0].rsplit("/", 1)[0]
    assert session.calls[-1] == (
        "run",
        (
            mailbox_empty_command(folder),
            True,
        ),
    )


def test_a_root_mailbox_empties_its_folder_when_the_first_write_fails() -> None:
    """A failed write of the proxy files still empties the root folder (SKY-902)."""

    class _NoWriteSession(_RecordingSession):
        """Refuse every file write."""

        def write_files(self, files: dict[str, str]) -> None:
            """Refuse the write.

            Args:
                files: Relative path to content.

            Raises:
                SandboxRejectedError: Always.
            """
            raise SandboxRejectedError("no write")

    session = _NoWriteSession()
    with pytest.raises(SandboxRejectedError, match="no write"):
        ModelMailbox(MagicMock()).run(session, "true")
    (_, (mkdir, _)), cleanup = session.calls
    folder = mkdir.split()[3]
    assert cleanup == (
        "run",
        (
            mailbox_empty_command(folder),
            True,
        ),
    )


def test_a_failed_mailbox_cleanup_is_logged_and_does_not_hide_the_result(caplog: pytest.LogCaptureFixture) -> None:
    """A root folder that root cannot empty leaves a warning, and the command's result still returns (SKY-902).

    Args:
        caplog: Captures the warning.
    """

    class _NoRemoveSession(_RecordingSession):
        """Fail the folder cleanup."""

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Raise for the cleanup, and record every other command.

            Args:
                command: The shell command line.
                **kwargs: The run options.

            Returns:
                The recorded result.

            Raises:
                SandboxRejectedError: The command is the cleanup.
            """
            if "/bin/rm -rf -- " in command:
                raise SandboxRejectedError("rm hung")
            return super().run(command, **kwargs)

    result = ModelMailbox(MagicMock()).run(_NoRemoveSession(), "true")
    assert result.exit_code == 0
    assert "could not empty the model mailbox folder" in caplog.text


def test_a_root_mailbox_empties_its_folder_only_after_a_stream_write_in_flight() -> None:
    """A stream part that is being written when the command ends lands before root empties the folder (SKY-902).

    A part written after that would stay in the folder, and a box snapshot
    would keep the answer.
    """
    started = threading.Event()

    class _StreamSession(_RecordingSession):
        """Send one MCP request, and hold the first stream part's write."""

        def __init__(self) -> None:
            """Start with an empty box."""
            super().__init__()
            self.files: dict[str, str] = {}

        def write_files(self, files: dict[str, str]) -> None:
            """Record the write; hold a stream part's write until the command has ended.

            Args:
                files: Relative path to content.
            """
            self.files.update(files)
            if any(path.endswith(".1.json") for path in files):
                started.set()
                time.sleep(0.3)
            super().write_files(files)

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Send the MCP request frame and end once its first part is being written.

            Args:
                command: The shell command line.
                **kwargs: The run options.

            Returns:
                The recorded result.
            """
            if "--noprofile" in command:
                config = next(text for path, text in self.files.items() if path.endswith("/config.json"))
                document = {"id": "c" * 32, "path": guest_model_proxy.MCP_PATH + "s", "body": "", "headers": {}}
                kwargs["on_output"]("stdout", json.loads(config)["prefix"] + json.dumps(document) + "\n")
                assert started.wait(5)
            return super().run(command, **kwargs)

    stream = iter([b"one", b"two"])
    dispatch = MagicMock(return_value=ModelHTTPResult(200, "text/event-stream", b"", stream=_Closing(stream)))
    session = _StreamSession()
    ModelMailbox(dispatch).run(session, "true")
    (part_kind, part), (last_kind, (last, _)) = session.calls[-2:]
    assert (part_kind, part) == ("write", [f"{part[0].rsplit('/', 1)[0]}/{'c' * 32}.1.json"])
    assert (last_kind, "/bin/rm -rf -- " in last) == ("run", True)


class _Closing:
    """Wrap an iterator with the ``close`` an event stream has."""

    def __init__(self, items: Iterator[bytes]) -> None:
        """Hold the parts.

        Args:
            items: The stream's parts.
        """
        self.items = items

    def __iter__(self) -> Iterator[bytes]:
        """Return the parts."""
        return self.items

    def close(self) -> None:
        """Do nothing, as a closed relay stream does."""


def test_a_guest_proxy_keeps_an_answer_that_it_cannot_remove(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A root-made answer folder refuses the guest's unlink; the guest still gets the answer (SKY-902).

    Args:
        tmp_path: The test folder.
        monkeypatch: Makes every unlink fail as in a root 0755 folder.
    """
    answer = tmp_path / "a.json"
    answer.write_text(json.dumps({"status": 200}))

    def refuse(self: Path, missing_ok: bool = False) -> None:
        """Refuse the unlink as a root-owned folder does.

        Args:
            missing_ok: Unused.

        Raises:
            PermissionError: Always.
        """
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "unlink", refuse)
    assert guest_model_proxy._wait(answer, 1.0) == {"status": 200}
    assert answer.exists()


def test_a_guest_proxy_still_removes_an_answer_in_its_own_folder(tmp_path: Path) -> None:
    """In the working-folder layout the guest removes each answer, as before (SKY-902).

    Args:
        tmp_path: The test folder.
    """
    answer = tmp_path / "a.json"
    answer.write_text(json.dumps({"status": 200}))
    assert guest_model_proxy._wait(answer, 1.0) == {"status": 200}
    assert not answer.exists()


def test_a_guest_proxy_keeps_its_bindings_next_to_its_answers_when_it_can(tmp_path: Path) -> None:
    """In its own mailbox folder the guest makes ``models`` next to ``responses``, as before (SKY-884).

    Args:
        tmp_path: The test folder.
    """
    (tmp_path / "responses").mkdir()
    assert guest_model_proxy._bindings_folder(tmp_path / "responses") == tmp_path.resolve() / "models"


def test_a_guest_proxy_makes_a_private_bindings_folder_in_a_root_mailbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A root-made mailbox refuses the guest's ``models`` folder, so the guest makes its own (SKY-902).

    Args:
        tmp_path: The test folder.
        monkeypatch: Makes the ``models`` mkdir fail and sends the private folder into ``tmp_path``.
    """
    (tmp_path / "mailbox" / "responses").mkdir(parents=True)
    real_mkdir = Path.mkdir

    def refuse(self: Path, *args: Any, **kwargs: Any) -> None:
        """Refuse ``models`` as a root-owned folder does, and make every other folder.

        Args:
            *args: The mkdir arguments.
            **kwargs: The mkdir options.

        Raises:
            PermissionError: The folder is ``models``.
        """
        if self.name == "models":
            raise PermissionError(13, "Permission denied", str(self))
        real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", refuse)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    bindings = guest_model_proxy._bindings_folder(tmp_path / "mailbox" / "responses")
    assert bindings is not None
    assert bindings.parent == tmp_path
    assert bindings.name.startswith(".app-model-bindings-")
    assert bindings.stat().st_mode & 0o777 == 0o700


def test_a_user_mailbox_falls_back_to_its_working_folder_when_root_cannot_make_folders() -> None:
    """A failed root mkdir does not stop a guest mailbox; it uses its working folder, as before (SKY-902)."""
    session = _RecordingSession(mkdir_code=1)
    ModelMailbox(MagicMock()).run(session, "true")
    assert [kind for kind, _ in session.calls] == ["run", "run", "write", "run"]
    folder = session.calls[2][1][0].rsplit("/", 1)[0]
    assert folder.startswith(".app-model-")


def test_a_user_mailbox_falls_back_to_its_working_folder_when_the_provider_refuses_sudo() -> None:
    """A provider that refuses sudo with an error does not stop a guest mailbox (SKY-902)."""

    class _RefusingSession(_RecordingSession):
        """Refuse every root command with an error, as some providers do."""

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Raise for a root command, and record every other one.

            Args:
                command: The shell command line.
                **kwargs: The run options.

            Returns:
                The recorded result.

            Raises:
                SandboxRejectedError: The command runs as root.
            """
            if kwargs.get("sudo"):
                raise SandboxRejectedError("sudo is not available")
            return super().run(command, **kwargs)

    session = _RefusingSession()
    ModelMailbox(MagicMock()).run(session, "true")
    assert [kind for kind, _ in session.calls] == ["write", "run"]
    assert session.calls[0][1][0].startswith(".app-model-")
    with pytest.raises(SandboxRejectedError):
        ModelMailbox(MagicMock()).run(_RefusingSession(), "true", sudo=True)


def test_a_guest_proxy_removes_its_private_bindings_folder_when_the_command_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A private bindings folder in /tmp goes away with its command, so guest commands do not fill /tmp (SKY-902).

    Args:
        tmp_path: The test folder.
        monkeypatch: Sets the proxy's arguments and its private folder.
    """
    private = tmp_path / f"{guest_model_proxy.BINDINGS_TEMP_PREFIX}x"
    private.mkdir(mode=0o700)
    (private / "binding").write_text("m")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"prefix": "P:", "response_dir": str(tmp_path / "responses"), "timeout_seconds": 5}))
    monkeypatch.setattr(guest_model_proxy, "_bindings_folder", lambda _: private)
    monkeypatch.setattr(guest_model_proxy, "_runs_as_root", lambda: False)
    monkeypatch.setattr(sys, "argv", ["proxy.py", str(config), "true"])
    # main sets the variable itself; setenv makes the fixture restore it afterwards.
    monkeypatch.setenv(guest_model_proxy.MODEL_BINDINGS_ENV, "")
    assert guest_model_proxy.main() == 0
    assert not private.exists()


def test_a_user_mailbox_without_root_capabilities_runs_no_root_command() -> None:
    """On Docker a guest mailbox leaves its folders to the file write, so the guest owns them (SKY-901)."""
    session = _RecordingSession(root_has_capabilities=False, root_file_writes=False)
    ModelMailbox(MagicMock()).run(session, "true")
    assert [kind for kind, _ in session.calls] == ["write", "run"]
    assert session.calls[1][1][1] is False


def test_a_root_mailbox_without_root_capabilities_has_the_parent_make_its_answer_folder() -> None:
    """On Docker the file write runs as the box user, so root makes no folder it could not write into."""
    session = _RecordingSession(root_has_capabilities=False, root_file_writes=False)
    ModelMailbox(MagicMock()).run(session, "true", sudo=True)
    (write_kind, written), (run_kind, (_, root)) = session.calls
    folder = written[0].rsplit("/", 1)[0]
    assert (write_kind, run_kind, root) == ("write", "run", True)
    assert written == [f"{folder}/config.json", f"{folder}/proxy.py", f"{folder}/responses/.keep"]
    assert folder.startswith(".app-model-")


def test_two_mcp_streams_write_their_parts_at_the_same_time() -> None:
    """Parallel MCP stage calls do not wait on each other's stream writes (SKY-624, SKY-902)."""
    meet = threading.Barrier(2, timeout=2)
    outcomes: list[bool] = []
    both = threading.Event()

    class _ParallelSession(_RecordingSession):
        """Send two MCP requests, and have their first parts meet inside the write."""

        def __init__(self) -> None:
            """Start with an empty box."""
            super().__init__()
            self.files: dict[str, str] = {}

        def write_files(self, files: dict[str, str]) -> None:
            """Record the write; a first stream part waits for the other one inside its write.

            Args:
                files: Relative path to content.
            """
            self.files.update(files)
            if any(path.endswith(".1.json") for path in files):
                try:
                    meet.wait()
                    outcomes.append(True)
                except threading.BrokenBarrierError:
                    outcomes.append(False)
                if len(outcomes) == 2:
                    both.set()
            super().write_files(files)

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Send both MCP request frames and end once both first parts are written.

            Args:
                command: The shell command line.
                **kwargs: The run options.

            Returns:
                The recorded result.
            """
            if "--noprofile" in command:
                config = next(text for path, text in self.files.items() if path.endswith("/config.json"))
                prefix = json.loads(config)["prefix"]
                for identity in ("d" * 32, "e" * 32):
                    document = {"id": identity, "path": guest_model_proxy.MCP_PATH + "s", "body": "", "headers": {}}
                    kwargs["on_output"]("stdout", prefix + json.dumps(document) + "\n")
                assert both.wait(5)
            return super().run(command, **kwargs)

    dispatch = MagicMock(
        side_effect=lambda *_: ModelHTTPResult(200, "text/event-stream", b"", stream=_Closing(iter([b"one"])))
    )
    ModelMailbox(dispatch).run(_ParallelSession(), "true")
    assert outcomes == [True, True]


def test_a_frame_after_the_command_ended_gets_no_answer() -> None:
    """A model frame that arrives after the command ends is not answered, so no answer lands after root empties the folder (SKY-902)."""

    class _LateSession(_RecordingSession):
        """Keep the output callback, to send a frame after the command ends."""

        def __init__(self) -> None:
            """Start with an empty box."""
            super().__init__()
            self.files: dict[str, str] = {}
            self.on_output: Callable[[str, str], None] | None = None

        def write_files(self, files: dict[str, str]) -> None:
            """Record the write.

            Args:
                files: Relative path to content.
            """
            self.files.update(files)
            super().write_files(files)

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Keep the mailbox command's output callback.

            Args:
                command: The shell command line.
                **kwargs: The run options.

            Returns:
                The recorded result.
            """
            if "--noprofile" in command:
                self.on_output = kwargs["on_output"]
            return super().run(command, **kwargs)

    dispatch = MagicMock()
    session = _LateSession()
    ModelMailbox(dispatch).run(session, "true")
    calls = len(session.calls)
    config = next(text for path, text in session.files.items() if path.endswith("/config.json"))
    document = {"id": "f" * 32, "path": "/v1/messages", "body": "", "headers": {}}
    assert session.on_output is not None
    session.on_output("stdout", json.loads(config)["prefix"] + json.dumps(document) + "\n")
    dispatch.assert_not_called()
    assert len(session.calls) == calls


def test_a_session_with_no_flags_keeps_a_guest_working_folder_and_gives_a_root_proxy_a_tmp_folder() -> None:
    """With no flags, a guest mailbox keeps its working folder and a root proxy gets a root /tmp folder (SKY-902)."""

    class _BareSession:
        """Record each command and file write, with no root rights named."""

        def __init__(self) -> None:
            """Start with an empty record."""
            self.calls: list[tuple[str, Any]] = []

        def write_files(self, files: dict[str, str]) -> None:
            """Record the written paths.

            Args:
                files: Relative path to content.
            """
            self.calls.append(("write", sorted(files)))

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Record the command and whether it runs as root.

            Args:
                command: The shell command line.
                **kwargs: The run options.

            Returns:
                A result with exit code 0.
            """
            self.calls.append(("run", (command, kwargs.get("sudo", False))))
            return CommandResult(exit_code=0)

    session = _BareSession()
    ModelMailbox(MagicMock()).run(session, "true")
    assert [kind for kind, _ in session.calls] == ["write", "run"]
    assert session.calls[0][1][0].startswith(".app-model-")
    assert session.calls[1][1][1] is False

    root = _BareSession()
    ModelMailbox(MagicMock()).run(root, "true", sudo=True)
    kind, (command, as_root) = root.calls[0]
    # A root proxy must never read answers from a folder the box user can swap (SKY-901).
    assert kind == "run"
    assert as_root is True
    assert "/tmp/.app-root-model-" in command


def test_a_mailbox_cleanup_with_a_nonzero_exit_is_logged_and_does_not_hide_the_result(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An rm that exits non-zero leaves a warning, the result still returns, and the rm has a 30 s limit (SKY-902).

    Args:
        caplog: Captures the warning.
    """
    session = _RecordingSession(rm_code=1)
    result = ModelMailbox(MagicMock()).run(session, "true")
    assert result.exit_code == 0
    assert "could not empty the model mailbox folder: exit 1" in caplog.text
    (kind, (rm, root)), options = session.calls[-1], session.options[-1]
    assert (kind, "/bin/rm -rf -- " in rm, root) == ("run", True, True)
    assert options["timeout_seconds"] == 30


def test_a_guest_mailbox_off_vercel_runs_no_root_command(caplog: pytest.LogCaptureFixture) -> None:
    """A guest mailbox on a provider whose file API is not root keeps its working folder (SKY-902).

    Local and Daytona refuse sudo, and another provider's file API could not
    write into a root folder. A root proxy there still gets root folders.

    Args:
        caplog: Captures any warning.
    """
    session = _RecordingSession(root_file_writes=False)
    ModelMailbox(MagicMock()).run(session, "true")
    assert [kind for kind, _ in session.calls] == ["write", "run"]
    assert session.calls[0][1][0].startswith(".app-model-")
    assert session.calls[1][1][1] is False
    assert "mailbox" not in caplog.text
    root = _RecordingSession(root_file_writes=False)
    ModelMailbox(MagicMock()).run(root, "true", sudo=True)
    (kind, (mkdir, sudo)), *_ = root.calls
    assert (kind, sudo) == ("run", True)
    assert mkdir.split()[3].startswith(vercel.ROOT_MODEL_PREFIX)


def test_the_bridge_sessions_copy_the_root_file_writes_flag() -> None:
    """Only a Vercel box tells the mailbox that its file API writes as root (SKY-902)."""

    class _Vercel(VercelEnvironment):
        """A Vercel provider class with no network setup."""

        def __init__(self) -> None:
            """Hold only the spec the bridge reads."""
            self.spec = SimpleNamespace(env={}, tags={})

    class _Other:
        """A provider that names no ``root_file_writes``."""

        def __init__(self) -> None:
            """Hold only the spec the bridge reads."""
            self.spec = SimpleNamespace(env={}, tags={})

    flags = []
    for environment in (_Vercel(), _Other()):
        bridge = AsyncBridgeSession(SimpleNamespace(environment=environment))
        flags.append((bridge.root_file_writes, ParentSandboxSession(bridge, None).root_file_writes))
    assert flags == [(True, True), (False, False)]


def test_a_root_mailbox_empties_its_folder_when_the_mkdir_call_raises() -> None:
    """A mkdir call that times out after the first folder exists still empties the root folder (SKY-902)."""

    class _RaisingSession(_RecordingSession):
        """Raise on the root mkdir, as a timeout or a dropped connection does."""

        def run(self, command: str, **kwargs: Any) -> CommandResult:
            """Raise for the mkdir and record every command.

            Args:
                command: The shell command line.
                **kwargs: The run options.

            Returns:
                The recorded result.

            Raises:
                TimeoutError: For the root mkdir.
            """
            result = super().run(command, **kwargs)
            if command.startswith("/bin/mkdir"):
                raise TimeoutError("mkdir")
            return result

    for sudo in (False, True):
        session = _RaisingSession()
        if sudo:
            with pytest.raises(TimeoutError, match="mkdir"):
                ModelMailbox(MagicMock()).run(session, "true", sudo=sudo)
        else:
            ModelMailbox(MagicMock()).run(session, "true", sudo=sudo)
        (_, (mkdir, _)), (kind, (rm, root)), *_ = session.calls
        folder = mkdir.split()[3]
        assert (kind, rm, root) == (
            "run",
            mailbox_empty_command(folder),
            True,
        )


def test_a_root_mailbox_empties_its_folder_when_only_the_answer_folder_fails() -> None:
    """When the first mkdir works and the second fails, root empties the folder and keeps it (SKY-902)."""
    for sudo in (False, True):
        session = _RecordingSession(mkdir_code=1)
        if sudo:
            with pytest.raises(RuntimeError, match="mailbox folders"):
                ModelMailbox(MagicMock()).run(session, "true", sudo=sudo)
        else:
            ModelMailbox(MagicMock()).run(session, "true", sudo=sudo)
        (_, (mkdir, _)), (kind, (rm, root)), *_ = session.calls
        folder = mkdir.split()[3]
        assert folder.startswith(vercel.ROOT_MODEL_PREFIX)
        assert (kind, rm, root) == (
            "run",
            mailbox_empty_command(folder),
            True,
        )
        assert session.options[1]["timeout_seconds"] == 30
