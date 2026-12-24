"""Wire tests: a chat LM never sends OpenRouter two different reasoning efforts (SKY-1324).

Each test builds the LM the way a hosted chat turn (or its side calls) does,
sends one call through the managed LiteLLM proxy path with the network
mocked at ``httpx``, then replays the proxy's own hop to OpenRouter the way
``deploy/litellm/config.yaml`` configures it. OpenRouter answers 400 when the
top-level ``reasoning_effort`` and ``reasoning.effort`` disagree.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import dspy
import httpx
import litellm
import pytest
from pydantic import SecretStr

from core.api import model_catalog
from core.api.model_catalog import CatalogModel, ModelCatalogResponse
from core.api.model_router import effective_reasoning_effort
from core.config import settings
from core.models import ModelConfig
from core.service_gateway.agents.generalist import build_hosted_suggest_lm, build_turn_lm

_GLM = "openrouter/z-ai/glm-5.3-flash"
_CLAUDE = "openrouter/anthropic/claude-opus-5.5"
_GPT = "openrouter/openai/gpt-5.4"
_PROXY_URL = "https://proxy.invalid/v1"


def _catalog() -> ModelCatalogResponse:
    """Build a catalog with GLM's ``max`` default and two other reasoning models.

    Returns:
        The catalog.
    """
    return ModelCatalogResponse(
        providers=[],
        models=[
            CatalogModel(
                value=_GLM, label="GLM", provider="openrouter", available=True, supports_thinking=True,
                reasoning_efforts=["low", "high", "max"], default_reasoning_effort="max",
                reasoning_default_enabled=True,
            ),
            CatalogModel(
                value=_CLAUDE, label="Opus", provider="openrouter", available=True, supports_thinking=True,
                reasoning_efforts=["low", "medium", "high", "xhigh", "max"], default_reasoning_effort="high",
                reasoning_default_enabled=False,
            ),
            CatalogModel(
                value=_GPT, label="GPT", provider="openrouter", available=True, supports_thinking=True,
                reasoning_efforts=["none", "low", "medium", "high", "xhigh"], default_reasoning_effort="medium",
                reasoning_default_enabled=True,
            ),
        ],
    )  # fmt: skip


def _completion(model: str) -> dict[str, Any]:
    """Return a minimal chat-completions response body.

    Args:
        model: The model id to report.

    Returns:
        The response body.
    """
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Route managed calls through a fake proxy and capture every request body.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The request bodies, in send order.
    """
    monkeypatch.setattr(settings, "litellm_proxy_url", _PROXY_URL)
    monkeypatch.setattr(settings, "litellm_proxy_api_key", SecretStr("sk-proxy"))
    monkeypatch.setattr(settings, "generalist_agent_base_url", "")
    monkeypatch.setattr(model_catalog, "_cached_response", _catalog())
    monkeypatch.setattr(model_catalog, "_cached_at_monotonic", time.monotonic())
    bodies: list[dict[str, Any]] = []

    def send(_client: httpx.Client | httpx.AsyncClient, request: httpx.Request, **_kwargs: Any) -> httpx.Response:
        """Record the body and answer without the network.

        Args:
            _client: The httpx client.
            request: The outgoing request.
            **_kwargs: Send options.

        Returns:
            A canned completion.
        """
        body = json.loads(request.content)
        bodies.append(body)
        return httpx.Response(200, json=_completion(str(body.get("model"))), request=request)

    async def asend(client: httpx.AsyncClient, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        """Record the body and answer without the network, for async calls.

        Args:
            client: The httpx async client.
            request: The outgoing request.
            **kwargs: Send options.

        Returns:
            A canned completion.
        """
        return send(client, request, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setattr(httpx.AsyncClient, "send", asend)
    monkeypatch.setattr(litellm, "drop_params", True)
    return bodies


def _openrouter_body(sent: list[dict[str, Any]]) -> dict[str, Any]:
    """Send the last proxy request on as the proxy does, and return what OpenRouter gets.

    Args:
        sent: The captured request bodies; the last one reached the proxy.

    Returns:
        The request body the proxy sends to OpenRouter.
    """
    body = dict(sent[-1])
    model = body.pop("model")
    assert not str(model).startswith(("litellm_proxy/", "openrouter/"))
    body.pop("stream", None)
    litellm.completion(
        **body,
        model=f"openrouter/{model}",
        api_key="sk-openrouter",
        api_base="https://openrouter.invalid/api/v1",
        allowed_openai_params=["reasoning_effort"],
    )
    return sent[-1]


def _assert_one_effort(body: dict[str, Any]) -> None:
    """Assert that the top-level effort, when sent, equals ``reasoning.effort``.

    Args:
        body: An OpenRouter request body.
    """
    native = (body.get("reasoning") or {}).get("effort")
    top = body.get("reasoning_effort")
    assert top is None or native is None or top == native, f"reasoning_effort={top!r}, reasoning.effort={native!r}"


@pytest.mark.parametrize(
    ("model", "picked", "expected"),
    [(_GLM, None, "max"), (_GLM, "high", "high"), (_CLAUDE, "max", "max"), (_GPT, "high", "high")],
)
def test_turn_lm_sends_openrouter_one_effort(
    sent: list[dict[str, Any]], model: str, picked: str | None, expected: str
) -> None:
    """A chat turn's request reaches OpenRouter with one effort, the one the turn resolved."""
    effort = effective_reasoning_effort(model, picked)
    assert effort == expected
    lm = build_turn_lm(ModelConfig(name=model, extra={"reasoning_effort": effort}))

    lm(messages=[{"role": "user", "content": "hi"}])
    final = _openrouter_body(sent)

    _assert_one_effort(final)
    assert final["reasoning"]["effort"] == expected


@pytest.mark.parametrize("model", [_GLM, _CLAUDE, _GPT])
def test_side_call_lm_sends_openrouter_one_effort(sent: list[dict[str, Any]], model: str) -> None:
    """A next-message suggestion call reaches OpenRouter with no conflicting effort."""
    lm = build_hosted_suggest_lm(model, 5.0)

    lm(messages=[{"role": "user", "content": "hi"}])

    _assert_one_effort(_openrouter_body(sent))


class _ThinkThenAnswer(dspy.Signature):
    """Answer the question."""

    question: str = dspy.InputField()
    reasoning: dspy.Reasoning = dspy.OutputField()
    answer: str = dspy.OutputField()


@pytest.mark.parametrize("model", [_GLM, _CLAUDE])
def test_max_effort_keeps_reasoning_fields_native(
    sent: list[dict[str, Any]], model: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At ``max``, dspy drops a ``Reasoning`` output field for native thinking, and the call sends one effort."""
    if model == _GLM:
        # The table in the litellm package does not know GLM under the proxy's name. Only the table on litellm's
        # GitHub does, so without this line the result depends on a download (SKY-1428).
        monkeypatch.setattr(litellm, "supports_reasoning", lambda _model: True)
    lm = build_turn_lm(ModelConfig(name=model, extra={"reasoning_effort": "max"}))
    call_kwargs: dict[str, Any] = {}

    adapted = dspy.Reasoning.adapt_to_native_lm_feature(_ThinkThenAnswer, "reasoning", lm, call_kwargs)
    lm(messages=[{"role": "user", "content": "hi"}], **call_kwargs)
    final = _openrouter_body(sent)

    assert list(adapted.output_fields) == ["answer"]
    assert call_kwargs == {"reasoning_effort": "max"}
    _assert_one_effort(final)
    assert final["reasoning"]["effort"] == "max"


def test_async_turn_lm_sends_openrouter_one_effort(sent: list[dict[str, Any]]) -> None:
    """An async call at ``max`` also reaches OpenRouter with one effort."""
    lm = build_turn_lm(ModelConfig(name=_GLM, extra={"reasoning_effort": "max"}))

    asyncio.run(lm.acall(messages=[{"role": "user", "content": "hi"}]))
    final = _openrouter_body(sent)

    _assert_one_effort(final)
    assert final["reasoning"]["effort"] == "max"
