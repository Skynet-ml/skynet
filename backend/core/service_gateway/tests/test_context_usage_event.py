"""Tests for the chat turn's ``context_usage`` event and its context rows (SKY-1334)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Any

import dspy
import dspy.clients.lm as dspy_lm
import litellm
import pytest
from litellm import ModelResponse

from core.api import model_catalog
from core.local import cli_token_pricing
from core.local.chat_providers import claude
from core.local.chat_providers.base import (
    ApprovalRequested,
    ChatMode,
    McpEndpoint,
    ProviderEvent,
    SessionConfig,
    TextDelta,
    TurnCompleted,
    TurnOptions,
    UsageUpdated,
)
from core.service_gateway.agents import cli_turn, compaction, generalist, pi_bridge, token_count, tokenizer_process
from core.service_gateway.agents.generalist import ApprovalRegistry, WizardState
from core.service_gateway.agents.open_tokenizers import source_for
from core.service_gateway.tests.test_pi_react import _ScriptedLM, _Session

# The Skynet route has no connector instructions or custom agents, and no memory files without standing instructions.
_PARTS = ["system_prompt", "builtin_tools", "connector_tools", "skills", compaction.MESSAGES_ROW]


def _call(
    prompt_tokens: int,
    *,
    system: str = "",
    chat: str = "",
    tools: list[dict[str, Any]] | None = None,
    output: int = 0,
    cost: float | None = None,
) -> dict[str, Any]:
    """Build one recorded model call, as ``_record_model_calls`` keeps it.

    Args:
        prompt_tokens: The call's input tokens.
        system: The system message text.
        chat: The text of the one chat message.
        tools: The call's tool schemas.
        output: The call's output tokens.
        cost: The call's cost in USD.

    Returns:
        The ``{messages, tools, usage, cost}`` dict.
    """
    return {
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": chat}],
        "tools": tools or [],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": output},
        "cost": cost,
    }


def _tool(name: str, size: int) -> dict[str, Any]:
    """Build an OpenAI tool schema whose description has ``size`` characters.

    Args:
        name: The tool name.
        size: The description length.

    Returns:
        The schema.
    """
    return {"type": "function", "function": {"name": name, "description": "d" * size, "parameters": {}}}


def _usage(calls: list[dict[str, Any]], previous: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    """Run :func:`generalist.turn_context_usage` with fixed connector and skill names.

    Args:
        calls: The turn's recorded calls.
        previous: The chat's stored state.
        **kwargs: Overrides of the default keyword arguments.

    Returns:
        What ``turn_context_usage`` returns.
    """
    options: dict[str, Any] = {
        "model": "openrouter/m1",
        "connector_names": {"linear_search"},
        "skill_names": ["review"],
        "skill_texts": ["k" * 1_000],
        "window": 200_000,
        "max_output": 8_192,
    }
    return generalist.turn_context_usage(calls, previous=previous, **{**options, **kwargs})


def _tokens(*texts: str, model: str = "openrouter/m1") -> list[int]:
    """Count each text as the split does.

    Args:
        *texts: The texts.
        model: The model id.

    Returns:
        The tokens of each text.
    """
    return token_count.count_parts(model, [[text] for text in texts], 60, source=source_for(model))


def _rows(data: dict[str, Any]) -> dict[str, int]:
    """Read an event's rows as ``{id: tokens}``.

    Args:
        data: The event data.

    Returns:
        The rows.
    """
    return {row["id"]: row["tokens"] for row in data["rows"]}


def test_the_threshold_for_an_8192_output_limit_is_the_window_minus_21192() -> None:
    """The reserve is 8,192 + 13,000, and compaction starts exactly at the threshold."""
    assert compaction.compact_reserve(8_192) == 21_192
    threshold = compaction.compact_threshold(200_000, 8_192)
    assert threshold == 178_808
    assert not compaction.should_compact(178_807, 200_000, 8_192)
    assert compaction.should_compact(178_808, 200_000, 8_192)


def test_the_inner_parts_sum_exactly_with_largest_remainders() -> None:
    """Rounded shares sum to the total, and a part with 0 characters gets 0 tokens."""
    assert compaction.largest_remainder([1, 1, 1], 10) == [4, 3, 3]
    assert compaction.largest_remainder([3, 0, 7, 0], 1_001) == [300, 0, 701, 0]
    assert sum(compaction.largest_remainder([13, 7, 29, 1], 997)) == 997
    assert compaction.largest_remainder([0, 0], 50) == [0, 0]


def test_the_first_turn_prices_the_messages_by_the_call_ratio() -> None:
    """Input tokens / request size prices the messages; the rest is the system prompt and the tools."""
    system_and_tools, parts = compaction.split_system_and_tools(
        10_000, 40_000, 8_000, {"system_prompt": 20_000, "builtin_tools": 12_000}
    )
    assert system_and_tools == 10_000 - 2_000
    assert parts == {"system_prompt": 5_000, "builtin_tools": 3_000}
    assert compaction.context_rows(9_000, parts) == [
        {"id": "system_prompt", "tokens": 5_000},
        {"id": "builtin_tools", "tokens": 3_000},
        {"id": "messages", "tokens": 1_000},
    ]


def test_turn_one_splits_the_rows_and_turn_two_reuses_the_split() -> None:
    """Turn 1 measures System and tools from its first call; turn 2 shows Messages = total - System and tools."""
    tools = [_tool("search_docs", 3_960), _tool("linear_search", 1_960)]
    first = _call(5_000, system="s" * 5_000, chat="u" * 2_000, tools=tools, cost=0.01)
    second = _call(7_000, system="s" * 5_000, chat="u" * 9_000, tools=tools, output=300, cost=0.02)

    report = _usage([first, second])
    assert report is not None
    data, state = report
    system, chat, *schemas = _tokens("s" * 5_000, "u" * 2_000, *(json.dumps(spec) for spec in tools))
    assert state["system_and_tools"] == 5_000 - round(chat * 5_000 / (system + chat + sum(schemas)))
    rows = _rows(data)
    assert list(rows) == _PARTS
    assert sum(rows[part] for part in _PARTS[:-1]) == state["system_and_tools"]
    assert rows["messages"] == 7_000 - state["system_and_tools"]
    assert all(rows[part] > 0 for part in ("skills", "builtin_tools", "connector_tools"))
    assert data["used_tokens"] == 7_000
    assert data["context_window"] == 200_000
    assert data["auto_compact_threshold"] == 200_000 - 21_192
    assert data["buffer_tokens"] == 21_192
    assert data["input_tokens"] == 12_000
    assert data["output_tokens"] == 300
    assert data["cost_usd"] == pytest.approx(0.03)

    later = _call(90_000, system="s" * 5_000, chat="u" * 300_000, tools=tools)
    next_report = _usage([later], previous=state)
    assert next_report is not None
    next_data, next_state = next_report
    assert next_state["system_and_tools"] == state["system_and_tools"]
    assert _rows(next_data)["messages"] == 90_000 - state["system_and_tools"]
    assert sum(_rows(next_data).values()) == 90_000


def test_a_real_dspy_history_entry_is_recorded_and_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_record_model_calls`` reads dspy's own entry: messages, ``kwargs.tools`` and the LiteLLM usage.

    Args:
        monkeypatch: Replaces LiteLLM's completion call, so no model runs.
    """

    def completion(request: dict[str, Any], num_retries: int, cache: Any = None) -> ModelResponse:
        """Answer like LiteLLM, with a fixed usage.

        Args:
            request: Unused.
            num_retries: Unused.
            cache: Unused.

        Returns:
            One assistant message with 4,000 input and 50 output tokens.
        """
        return ModelResponse(
            model="openai/m1",
            choices=[{"message": {"role": "assistant", "content": "hi"}}],
            usage={"prompt_tokens": 4_000, "completion_tokens": 50},
        )

    monkeypatch.setattr(dspy_lm, "litellm_completion", completion)
    lm = dspy.LM("openai/m1", cache=False)
    calls = generalist._record_model_calls(lm)
    tools = [_tool("search_docs", 2_000)]
    lm(messages=[{"role": "system", "content": "s" * 4_000}, {"role": "user", "content": "u" * 4_000}], tools=tools)

    assert len(calls) == 1
    assert calls[0]["tools"] == tools
    assert calls[0]["messages"][1]["content"] == "u" * 4_000
    report = _usage(calls)
    assert report is not None
    data, state = report
    assert (data["used_tokens"], data["output_tokens"]) == (4_000, 50)
    assert 0 < state["system_and_tools"] < 4_000
    assert _rows(data)["builtin_tools"] > 0


def test_the_cost_is_the_provider_reported_cost_not_litellms_estimate(monkeypatch: pytest.MonkeyPatch) -> None:
    """LiteLLM prices an unknown model at 0.0; the event sends OpenRouter's ``usage.cost`` instead (SKY-1353).

    Args:
        monkeypatch: Replaces LiteLLM's completion call, so no model runs.
    """
    costs = iter([0.004, 0.006, None])

    def completion(request: dict[str, Any], num_retries: int, cache: Any = None) -> ModelResponse:
        """Answer like LiteLLM on OpenRouter: the provider's cost in ``usage``, LiteLLM's own 0.0 beside it.

        Args:
            request: Unused.
            num_retries: Unused.
            cache: Unused.

        Returns:
            One assistant message with 4,000 input and 50 output tokens.
        """
        usage: dict[str, Any] = {"prompt_tokens": 4_000, "completion_tokens": 50}
        if (cost := next(costs)) is not None:
            usage["cost"] = cost
        response = ModelResponse(
            model="openrouter/openai/m1", choices=[{"message": {"role": "assistant", "content": "hi"}}], usage=usage
        )
        response._hidden_params["response_cost"] = 0.0
        return response

    monkeypatch.setattr(dspy_lm, "litellm_completion", completion)
    lm = dspy.LM("openrouter/openai/m1", cache=False)
    calls = generalist._record_model_calls(lm)
    messages = [{"role": "system", "content": "s" * 4_000}, {"role": "user", "content": "u" * 4_000}]
    lm(messages=messages)
    lm(messages=messages)

    assert [call["cost"] for call in calls] == [0.004, 0.006]
    report = _usage(calls)
    assert report is not None
    assert report[0]["cost_usd"] == pytest.approx(0.01)

    lm(messages=messages)
    assert calls[-1]["cost"] is None
    unknown = _usage(calls)
    assert unknown is not None
    assert unknown[0]["cost_usd"] is None


def test_a_known_cost_is_sent_and_an_unknown_cost_is_none() -> None:
    """The providers' reported cost is sent; one call with no cost makes the total ``None``, not a part or 0.0."""
    priced = _call(1_000, system="s" * 1_000, chat="u" * 1_000, cost=0.02)
    known = _usage([priced])
    assert known is not None
    assert known[0]["cost_usd"] == pytest.approx(0.02)

    unknown = _usage([priced, _call(1_000, system="s" * 1_000, chat="u" * 1_000)])
    assert unknown is not None
    assert unknown[0]["cost_usd"] is None


def _cli_config(model: str, fast_mode: bool = False) -> SessionConfig:
    """Build a CLI session config for a cost test.

    Args:
        model: The provider-local model id.
        fast_mode: Whether the composer's fast mode is on.

    Returns:
        The config.
    """
    return SessionConfig(
        model=model,
        cwd=Path.home(),
        mode=ChatMode.AUTO,
        mcp=McpEndpoint("skynet", "", ""),
        system_prompt="",
        options=TurnOptions(fast_mode=fast_mode),
    )


_CLI_TABLE = cli_token_pricing.build_rate_table(
    {
        "cli-test": {
            "input_cost_per_token": 2e-06,
            "output_cost_per_token": 1e-05,
            "cache_read_input_token_cost": 2e-07,
        }
    }
)


@pytest.fixture
def _priced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve a price table that lists only ``cli-test``.

    Args:
        monkeypatch: Replaces the price table.
    """
    monkeypatch.setattr(cli_turn, "rate_table", lambda state_dir: cli_token_pricing.RateTable(_CLI_TABLE, "fresh", 0))


def _call_cost(input_tokens: int, cached: int, output: int) -> float:
    """Price one call of ``cli-test`` by hand.

    Args:
        input_tokens: Input tokens, the cached ones included.
        cached: The cached part.
        output: Output tokens.

    Returns:
        The cost in USD.
    """
    return (input_tokens - cached) * 2e-06 + cached * 2e-07 + output * 1e-05


async def _turn_cost(model: str, events: list[ProviderEvent]) -> Any:
    """Run one CLI turn over fixed events and return the cost its context_usage event sends.

    Args:
        model: The provider-local model id.
        events: The provider's events.

    Returns:
        The event's ``cost_usd``.
    """
    out: list[dict[str, Any]] = []
    provider: Any = _Provider(events)
    await cli_turn._stream_turn(provider, _cli_config(model), "hi", set(), out.append, _never)
    [cost] = [event["data"]["cost_usd"] for event in out if event["event"] == "context_usage"]
    return cost


@pytest.mark.usefixtures("_priced")
async def test_a_cli_turn_keeps_the_cost_the_cli_reports() -> None:
    """Claude Code's own ``total_cost_usd`` wins over the list-price estimate (SKY-1353)."""
    events: list[ProviderEvent] = [
        UsageUpdated(1_500, input_tokens=1_000, cached_input_tokens=0, output_tokens=500),
        UsageUpdated(1_500, input_tokens=1_000, cached_input_tokens=0, output_tokens=500, cost_usd=0.5),
    ]

    assert await _turn_cost("cli-test", events) == 0.5


@pytest.mark.usefixtures("_priced")
async def test_a_cli_turn_with_no_reported_cost_sums_the_estimate_of_each_call() -> None:
    """A CLI with no cost of its own (Codex) sends the Usage tab's estimate, summed over the turn's calls (SKY-1353).

    A call that the CLI reports again (Claude Code's start and output, Muse's context fill) counts once.
    """
    events: list[ProviderEvent] = [
        UsageUpdated(1_000, 200_000, input_tokens=1_000, cached_input_tokens=0, output_tokens=0),
        UsageUpdated(1_200, 200_000, input_tokens=1_000, cached_input_tokens=0, output_tokens=200),
        UsageUpdated(1_200, 200_000),
        UsageUpdated(2_500, 200_000, input_tokens=2_000, cached_input_tokens=900, output_tokens=500),
        UsageUpdated(3_100, 200_000, input_tokens=3_000, cached_input_tokens=1_900, output_tokens=100),
    ]

    expected = _call_cost(1_000, 0, 200) + _call_cost(2_000, 900, 500) + _call_cost(3_000, 1_900, 100)
    assert await _turn_cost("cli-test", events) == pytest.approx(expected)


def test_the_estimate_prices_cache_writes_as_the_usage_tab_does() -> None:
    """Cache writes inside the input get the cache-write rate, as ``price_record`` gives them (SKY-1353)."""
    table = cli_token_pricing.build_rate_table(
        {
            "claude-x": {
                "input_cost_per_token": 3e-06,
                "output_cost_per_token": 1.5e-05,
                "cache_read_input_token_cost": 3e-07,
                "cache_creation_input_token_cost": 3.75e-06,
            }
        }
    )
    # One call: 1,000 uncached, 20,000 cache writes, 5,000 cache reads, 500 output.
    estimate = cli_token_pricing.estimate_cost_usd(
        table, "claude-x", input_tokens=26_000, cached_input_tokens=5_000, output_tokens=500, cache_write_tokens=20_000
    )
    rates = cli_token_pricing.lookup_rates(table, "claude-x")
    assert rates is not None
    totals = {"uncached": 1_000, "cached": 5_000, "cache_creation": 20_000, "output": 500}

    assert estimate == pytest.approx(cli_token_pricing.price_record(rates, totals).cost_usd)
    assert estimate == pytest.approx(0.087)


async def test_a_cli_turn_prices_each_calls_cache_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn's estimate gives cache writes the cache-write rate, as ``price_record`` does (SKY-1353).

    Args:
        monkeypatch: Replaces the price table.
    """
    table = cli_token_pricing.build_rate_table(
        {
            "cli-cache": {
                "input_cost_per_token": 3e-06,
                "output_cost_per_token": 1.5e-05,
                "cache_read_input_token_cost": 3e-07,
                "cache_creation_input_token_cost": 3.75e-06,
            }
        }
    )
    monkeypatch.setattr(cli_turn, "rate_table", lambda state_dir: cli_token_pricing.RateTable(table, "fresh", 0))
    events: list[ProviderEvent] = [
        # One call, reported at its start and again with its output: 1,000 uncached, 20,000 writes, 5,000 reads.
        UsageUpdated(
            26_001, input_tokens=26_000, cached_input_tokens=5_000, output_tokens=1, cache_write_tokens=20_000
        ),
        UsageUpdated(
            26_500, input_tokens=26_000, cached_input_tokens=5_000, output_tokens=500, cache_write_tokens=20_000
        ),
        # A second call: 2,000 uncached, 4,000 writes, 25,000 reads.
        UsageUpdated(
            31_300, input_tokens=31_000, cached_input_tokens=25_000, output_tokens=300, cache_write_tokens=4_000
        ),
    ]
    rates = cli_token_pricing.lookup_rates(table, "cli-cache")
    assert rates is not None
    expected = sum(
        cli_token_pricing.price_record(rates, totals).cost_usd
        for totals in (
            {"uncached": 1_000, "cached": 5_000, "cache_creation": 20_000, "output": 500},
            {"uncached": 2_000, "cached": 25_000, "cache_creation": 4_000, "output": 300},
        )
    )

    assert await _turn_cost("cli-cache", events) == pytest.approx(expected)


@pytest.mark.usefixtures("_priced")
async def test_a_cli_turn_on_an_unpriced_model_sends_no_cost() -> None:
    """A model with no list price, or a turn with no token counts, sends ``None``, never 0.0 (SKY-1353)."""
    counted = UsageUpdated(1_500, input_tokens=1_000, cached_input_tokens=0, output_tokens=500)

    assert await _turn_cost("unknown-model", [counted]) is None
    assert await _turn_cost("cli-test", [UsageUpdated(1_500, 200_000)]) is None


@pytest.mark.usefixtures("_priced")
async def test_a_cli_turn_with_one_total_for_all_its_calls_sends_no_estimate() -> None:
    """One total for many calls (agy, GLM) could cross a long-context tier, so it gets no estimate (SKY-1353)."""
    total = UsageUpdated(1_500, input_tokens=1_000, cached_input_tokens=0, output_tokens=500, turn_total=True)
    reported = dataclasses.replace(total, cost_usd=0.25)

    assert await _turn_cost("cli-test", [total]) is None
    assert await _turn_cost("cli-test", [reported]) == 0.25


async def test_a_stop_while_the_turn_waits_for_prices_still_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stop during the end-of-turn price wait still sends the report and the expired card, and leaks no task.

    Args:
        monkeypatch: Replaces the price table and the approval card.
    """
    release = threading.Event()
    waiting = asyncio.Event()

    def slow(state_dir: str) -> cli_token_pricing.RateTable:
        """Block like a download until the test ends.

        Args:
            state_dir: Unused.

        Returns:
            The table.
        """
        release.wait(5)
        return cli_token_pricing.RateTable(_CLI_TABLE, "fresh", 0)

    async def never_answered(_pending: dict[str, Any]) -> tuple[bool, str]:
        """Wait for an answer that never comes.

        Args:
            _pending: Unused.

        Returns:
            Never.
        """
        await asyncio.Event().wait()
        return False, ""

    real_wait = asyncio.wait

    async def wait(*args: Any, **kwargs: Any) -> Any:
        """Signal the price wait, then wait as asyncio does.

        Args:
            *args: Passed on.
            **kwargs: Passed on.

        Returns:
            What ``asyncio.wait`` returns.
        """
        waiting.set()
        return await real_wait(*args, **kwargs)

    monkeypatch.setattr(cli_turn, "rate_table", slow)
    monkeypatch.setattr(cli_turn.asyncio, "wait", wait)
    events: list[ProviderEvent] = [
        ApprovalRequested("r1", "command", "rm", "", {}),
        UsageUpdated(1_500, input_tokens=1_000, cached_input_tokens=0, output_tokens=500),
        TurnCompleted(None),
    ]
    out: list[dict[str, Any]] = []
    provider: Any = _Provider(events)
    before = asyncio.all_tasks()
    try:
        turn = asyncio.create_task(
            cli_turn._stream_turn(provider, _cli_config("cli-test"), "hi", set(), out.append, never_answered)
        )
        await asyncio.wait_for(waiting.wait(), 2)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
    finally:
        release.set()
    assert [event["event"] for event in out if event["event"] in ("context_usage", "approval_expired")] == [
        "context_usage",
        "approval_expired",
    ]
    assert asyncio.all_tasks() - before - {asyncio.current_task()} == set()


async def test_a_cli_turn_never_waits_on_a_slow_price_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """A price table that is still downloading sends no cost and holds the turn only for the short wait (SKY-1353).

    Args:
        monkeypatch: Replaces the price table and shortens the wait.
    """
    release = threading.Event()

    def slow(state_dir: str) -> cli_token_pricing.RateTable:
        """Block like a download until the test ends.

        Args:
            state_dir: Unused.

        Returns:
            The table.
        """
        release.wait(5)
        return cli_token_pricing.RateTable(_CLI_TABLE, "fresh", 0)

    monkeypatch.setattr(cli_turn, "rate_table", slow)
    monkeypatch.setattr(cli_turn, "_PRICE_WAIT_SECONDS", 0.05)
    try:
        counted = UsageUpdated(1_500, input_tokens=1_000, cached_input_tokens=0, output_tokens=500)
        assert await asyncio.wait_for(_turn_cost("cli-test", [counted]), 2) is None
    finally:
        release.set()


def test_only_the_first_and_the_last_measured_call_keep_their_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recorder drops the requests between them, and the report stays the same.

    Args:
        monkeypatch: Replaces LiteLLM's completion call, so no model runs.
    """
    prompt_tokens = iter([0, 4_000, 6_000, 7_000, 9_000])

    def completion(request: dict[str, Any], num_retries: int, cache: Any = None) -> ModelResponse:
        """Answer like LiteLLM, with the next fixed input token count.

        Args:
            request: Unused.
            num_retries: Unused.
            cache: Unused.

        Returns:
            One assistant message with the next input count and 50 output tokens.
        """
        return ModelResponse(
            model="openai/m1",
            choices=[{"message": {"role": "assistant", "content": "hi"}}],
            usage={"prompt_tokens": next(prompt_tokens), "completion_tokens": 50},
        )

    monkeypatch.setattr(dspy_lm, "litellm_completion", completion)
    lm = dspy.LM("openai/m1", cache=False)
    calls = generalist._record_model_calls(lm)
    tools = [_tool("search_docs", 2_000)]
    requests = [
        [{"role": "system", "content": "s" * 4_000}, {"role": "user", "content": "u" * (4_000 + 1_000 * step)}]
        for step in range(5)
    ]
    for messages in requests:
        lm(messages=messages, tools=tools)

    assert [call["messages"] is not None for call in calls] == [False, True, False, False, True]
    assert [call["tools"] is not None for call in calls] == [False, True, False, False, True]
    assert calls[1]["messages"][1]["content"] == requests[1][1]["content"]
    assert [call["usage"]["prompt_tokens"] for call in calls] == [0, 4_000, 6_000, 7_000, 9_000]
    full = [{**call, "messages": messages, "tools": tools} for call, messages in zip(calls, requests, strict=True)]
    assert _usage(calls) == _usage(full)


@pytest.mark.parametrize(
    "change",
    [{"model": "openrouter/m2"}, {"skill_names": ["review", "deploy"]}, {"tools": [_tool("new_tool", 100)]}],
)
def test_a_tool_skill_or_model_change_measures_the_split_again(change: dict[str, Any]) -> None:
    """A changed tool set, skill set or model makes the turn measure System and tools again.

    Args:
        change: What changes between the two turns.
    """
    tools = change.pop("tools", [_tool("search_docs", 1_000)])
    _, state = _usage([_call(4_000, system="s" * 4_000, chat="u" * 4_000, tools=[_tool("search_docs", 1_000)])])
    stale = {**state, "system_and_tools": 1}
    report = _usage([_call(4_000, system="s" * 4_000, chat="u" * 4_000, tools=tools)], previous=stale, **change)
    assert report is not None
    assert report[1]["system_and_tools"] != 1


def test_the_first_call_counts_a_replayed_tool_call_and_reasoning_as_messages() -> None:
    """A replayed submit's arguments and the reasoning are message tokens, not system tokens."""
    arguments = json.dumps({"spec": "a" * 7_990})
    call = _call(5_000, system="s" * 2_000, chat="u" * 1_000)
    call["messages"].append(
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "r" * 1_000,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "submit", "arguments": arguments}}],
        }
    )
    _, state = _usage([call], skill_texts=[])
    system, *messages = _tokens("s" * 2_000, "u" * 1_000, "r" * 1_000, "submit", arguments)
    assert state["system_and_tools"] == 5_000 - round(sum(messages) * 5_000 / (system + sum(messages)))
    assert generalist._message_texts({"role": "user", "content": [{"type": "image_url", "image_url": {}}]}) == []


def test_the_turn_start_drops_the_images_the_replay_does_not_send() -> None:
    """The stored turn start is the first call's input less a low guess for each image."""
    call = _call(9_000, system="s" * 2_000)
    call["messages"][1]["content"] = [
        {"type": "text", "text": "look"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,BB"}},
    ]
    later = _call(30_000, system="s" * 2_000, output=500)
    _, state = _usage([call, later])
    assert state["turn_start"] == 9_000 - 2 * compaction.IMAGE_TOKENS


def test_images_do_not_count_as_system_and_tool_tokens() -> None:
    """Image tokens are not in the split, so a turn with images keeps the system and tool tokens of one without."""
    plain = _call(6_000, system="s" * 20_000, chat="u" * 400)
    pictured = _call(6_000 + 2 * compaction.IMAGE_TOKENS, system="s" * 20_000)
    pictured["messages"][1]["content"] = [
        {"type": "text", "text": "u" * 400},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,BB"}},
    ]
    _, without = _usage([plain])
    _, with_images = _usage([pictured])
    assert with_images["system_and_tools"] == without["system_and_tools"]
    assert with_images["parts"] == without["parts"]


def test_a_named_skill_measures_the_split_again_and_its_absence_does_too() -> None:
    """A skill the message names joins the prompt for one turn, so both that turn and the next measure again."""
    tools = [_tool("search_docs", 1_000)]
    _, plain = _usage([_call(4_000, system="s" * 4_000, chat="u" * 4_000, tools=tools)])
    named = _usage(
        [_call(4_000, system="s" * 4_000, chat="u" * 4_000, tools=tools)],
        previous={**plain, "system_and_tools": 1},
        named_skills=["review"],
    )
    assert named is not None
    assert named[1]["system_and_tools"] != 1
    assert named[1]["fingerprint"] != plain["fingerprint"]
    after = _usage(
        [_call(4_000, system="s" * 4_000, chat="u" * 4_000, tools=tools)],
        previous={**named[1], "system_and_tools": 1},
    )
    assert after is not None
    assert after[1]["system_and_tools"] != 1
    assert after[1]["fingerprint"] == plain["fingerprint"]


def test_a_changed_system_prompt_measures_the_split_again() -> None:
    """A new files prompt or environment block in the system message makes the turn measure again."""
    tools = [_tool("search_docs", 1_000)]
    _, state = _usage([_call(4_000, system="s" * 4_000, chat="u" * 4_000, tools=tools)])
    stale = {**state, "system_and_tools": 1}
    same = _usage([_call(4_000, system="s" * 4_000, chat="u" * 4_000, tools=tools)], previous=stale)
    assert same is not None
    assert same[1]["system_and_tools"] == 1
    files = _usage([_call(4_000, system="s" * 4_000 + "\nFiles: a.py", chat="u" * 4_000, tools=tools)], previous=stale)
    assert files is not None
    assert files[1]["system_and_tools"] != 1
    assert files[1]["fingerprint"] != state["fingerprint"]


def test_replayed_reasoning_details_count_as_message_text() -> None:
    """OpenRouter and MiniMax replay their thinking in ``reasoning_details``; its text fills the prompt too."""
    details = [
        {"type": "reasoning.text", "text": "r" * 100},
        {"type": "reasoning.summary", "summary": "s" * 10},
        {"type": "reasoning.encrypted", "data": "opaque"},
    ]
    message = {"role": "assistant", "content": "ok", "reasoning_details": details}
    assert generalist._message_texts(message) == ["ok", "r" * 100, "s" * 10]
    both = {"role": "assistant", "content": "ok", "reasoning_content": "r" * 100, "reasoning_details": details}
    assert generalist._message_texts(both) == ["ok", "r" * 100]


def test_a_small_window_reports_a_threshold_at_half_the_window() -> None:
    """A 16k window inside the reserve still gets a threshold, and the buffer is the rest of the window."""
    report = _usage([_call(1_000, system="s" * 1_000, chat="u" * 1_000)], window=16_000)
    assert report is not None
    data, _ = report
    assert data["auto_compact_threshold"] == 8_000
    assert data["buffer_tokens"] == 8_000


_HEBREW = "הסוכן קורא את הקבצים ומריץ את הבדיקות לפני שהוא עונה. " * 40
_ENGLISH = "The agent reads the files and runs the tests before it answers. " * 40


@pytest.mark.parametrize("model", ["openrouter/openai/gpt-6-astra", "openrouter/anthropic/claude-opus-5.5"])
def test_the_rows_follow_the_tokens_of_each_part_not_its_length(model: str) -> None:
    """A Hebrew chat takes more of the total than its share of the characters.

    Args:
        model: The turn's model id.
    """
    data, _ = _usage([_call(10_000, system=_ENGLISH, chat=_HEBREW)], model=model, skill_texts=[])
    english, hebrew = _tokens(_ENGLISH, _HEBREW, model=model)
    rows = _rows(data)
    assert rows["messages"] == round(10_000 * hebrew / (english + hebrew))
    assert rows["messages"] > 1.2 * 10_000 * len(_HEBREW) / len(_ENGLISH + _HEBREW)
    assert sum(rows.values()) == 10_000


@pytest.mark.parametrize(
    ("model", "exact"),
    [
        ("openrouter/openai/gpt-5.6-sol", True),
        ("openai/gpt-4.1-mini", True),
        ("litellm_proxy/openai/o3", True),
        ("openrouter/openai/gpt-6-astra", False),
        ("openai/gpt-4-turbo", False),
        ("openrouter/openai/gpt-oss", False),
        ("openrouter/anthropic/claude-opus-5.5", False),
        ("openrouter/google/gemini-3.8-flash", False),
        ("openrouter/x-ai/grok-4.7", False),
        ("someone/gpt-5-clone", False),
    ],
)
def test_only_openais_own_list_is_exact_with_the_bundled_files(model: str, exact: bool) -> None:
    """A model with no published tokenizer keeps the estimate.

    Args:
        model: The turn's model id.
        exact: Whether the bundled tokenizer is the model's own.
    """
    assert token_count.exact_tokenizer(model, source_for(model)) == exact
    data, state = _usage([_call(10_000, system=_ENGLISH, chat=_HEBREW)], model=model, skill_texts=[])
    assert data["count_method"] == state["count_method"] == ("tokenizer" if exact else "estimate")
    counted = _tokens(_ENGLISH, model=model)[0]
    assert (_rows(data)["system_prompt"] == counted) == exact
    assert sum(_rows(data).values()) == 10_000


# Counts words. Its first process waits for the file "go", or dies at the first request.
_WORD_COUNTER = """
import json, pathlib, sys, time
folder, problem = pathlib.Path(sys.argv[1]), sys.argv[2]
first = not (folder / "started").exists()
(folder / "started").touch()
for line in sys.stdin:
    if first and problem == "dies":
        sys.exit(1)
    while not (folder / "go").exists():
        time.sleep(0.01)
    parts = json.loads(line)["parts"]
    print(json.dumps({"tokens": [sum(len(text.split()) for text in texts) for texts in parts]}), flush=True)
"""


@pytest.mark.parametrize("problem", ["slow", "dies"])
async def test_a_chat_on_an_open_weight_model_counts_on_a_later_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, problem: str
) -> None:
    """A tokenizer that is not ready gives one turn an estimate, and the same chat then gets the real count.

    Args:
        monkeypatch: Puts a fake helper process in place.
        tmp_path: Tells the helper when its load ends.
        problem: What goes wrong on the first turn.
    """
    command = [sys.executable, "-c", _WORD_COUNTER, str(tmp_path), problem]
    monkeypatch.setattr(tokenizer_process, "_COMMAND", command)
    monkeypatch.setattr(token_count, "tokenizer_process", tokenizer_process.TokenizerProcess())
    monkeypatch.setattr(generalist, "_TOKEN_COUNT_SECONDS", 0.1 if problem == "slow" else 30)
    options: dict[str, Any] = {
        "model": "openrouter/z-ai/glm-5.3",
        "connector_names": set(),
        "skill_names": [],
        "skill_texts": [],
        "window": None,
        "max_output": None,
    }
    call = _call(10_000, system=_ENGLISH, chat="go")
    events: list[dict[str, Any]] = []
    report = partial(generalist._report_context_usage, [call], emit=events.append, todo_counts={}, **options)
    await report(previous=None)
    assert events[0]["data"]["count_method"] == "estimate"
    (tmp_path / "go").touch()
    monkeypatch.setattr(generalist, "_TOKEN_COUNT_SECONDS", 30)
    await report(previous=events[1]["data"])
    assert events[2]["data"]["count_method"] == "tokenizer"
    assert _rows(events[2]["data"])["system_prompt"] == len(_ENGLISH.split())


# Loads at once, answers a short text and never ends the count of a long one.
_STUCK_ON_LONG_TEXTS = """
import json, sys, time
for line in sys.stdin:
    parts = json.loads(line)["parts"]
    if any(len(text) > 1000 for texts in parts for text in texts):
        time.sleep(600)
    print(json.dumps({"tokens": [1] * len(parts)}), flush=True)
"""


async def test_only_one_turn_waits_for_a_text_that_is_too_long_for_a_loaded_tokenizer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A long open-weight chat waits once, and counts again only when its fixed parts change.

    Args:
        monkeypatch: Puts a fake helper process in place.
    """
    helper = tokenizer_process.TokenizerProcess()
    monkeypatch.setattr(tokenizer_process, "_COMMAND", [sys.executable, "-c", _STUCK_ON_LONG_TEXTS])
    monkeypatch.setattr(token_count, "tokenizer_process", helper)
    options: dict[str, Any] = {
        "model": "openrouter/z-ai/glm-5.3",
        "connector_names": set(),
        "skill_names": [],
        "skill_texts": [],
        "window": None,
        "max_output": None,
    }
    events: list[dict[str, Any]] = []
    report = partial(generalist._report_context_usage, emit=events.append, todo_counts={}, **options)
    monkeypatch.setattr(generalist, "_TOKEN_COUNT_SECONDS", 30)
    await report([_call(10_000, system="short", chat="go")], previous=None)
    assert events[0]["data"]["count_method"] == "tokenizer"
    monkeypatch.setattr(generalist, "_TOKEN_COUNT_SECONDS", 0.5)
    long = _call(10_000, system="short", chat="go " * 1000)
    try:
        await report([long], previous=None)
        assert events[2]["data"]["count_method"] == "estimate"
        asked: list[Any] = []
        monkeypatch.setattr(generalist, "count_parts", lambda *args: asked.append(args) or [1] * len(args[1]))
        await report([long], previous=events[3]["data"])
        assert not asked
        await report([_call(10_000, system="changed", chat="go")], previous=events[3]["data"])
        assert len(asked) == 1
    finally:
        assert helper._process is not None
        helper._process.kill()


def test_an_exact_count_never_gives_the_tools_more_than_the_call_has() -> None:
    """OpenAI can write a schema shorter than its JSON, so the tools take only what the other parts leave."""
    model = "openai/gpt-5.6"
    system, chat = _tokens(_ENGLISH, _HEBREW, model=model)
    call = _call(system + chat + 30, system=_ENGLISH, chat=_HEBREW, tools=[_tool("read_file", 900)])
    rows = _rows(_usage([call], model=model, skill_texts=[])[0])
    assert (rows["system_prompt"], rows["builtin_tools"], rows["messages"]) == (system, 30, chat)


def test_standing_instructions_have_their_own_row() -> None:
    """The user's instructions leave the system prompt row, also when DSPy gave them other white space."""
    memory = "Answer in short sentences.\n\nNever use a table."
    call = _call(10_000, system=f"{_ENGLISH}\n        {memory.replace(chr(10), chr(10) + '        ')}\nEnd.", chat="go")
    with_memory = _rows(_usage([call], model="openai/gpt-5.6", skill_texts=[], memory_text=memory)[0])
    without = _rows(_usage([call], model="openai/gpt-5.6", skill_texts=[])[0])
    assert "memory_files" not in without
    assert with_memory["memory_files"] > 0
    assert with_memory["system_prompt"] + with_memory["memory_files"] == without["system_prompt"]


@pytest.mark.parametrize("model", ["openai/gpt-5.6", "openrouter/anthropic/claude-opus-5.5"])
def test_the_rows_name_the_tools_and_skills_they_hold(model: str) -> None:
    """Each item has its share of its row, the largest first, and no item holds the text of a prompt.

    Args:
        model: The turn's model id.
    """
    listing = "Skills:\n- review: Reads a diff.\n- team:deploy: Ships it.\n- unknown: Not a skill."
    picked = '<skill name="review">\n- team:deploy: a line of the skill\nstep one\n</skill>'
    call = _call(
        20_000,
        system=f"{_ENGLISH}\n{listing}\n{picked}",
        chat="go",
        tools=[_tool("bash", 50), _tool("read_file", 900), _tool("linear__search", 90), _tool("notion_import", 40)],
    )
    options: dict[str, Any] = {
        "model": model,
        "connector_names": {"linear__search", "notion_import"},
        "skill_names": ["review", "team:deploy"],
        "named_skills": ["review"],
        "skill_texts": [listing, picked],
    }
    data, state = _usage([call], **options)
    items = {row["id"]: row.get("items") for row in data["rows"]}
    names = {part: [(item["name"], item.get("source")) for item in held] for part, held in items.items() if held}
    assert names == {
        "builtin_tools": [("read_file", None), ("bash", None)],
        "connector_tools": [("search", "linear"), ("notion_import", "notion")],
        "skills": [("review", None), ("team:deploy", None)],
    }
    for part, held in items.items():
        assert sum(item["tokens"] for item in held or []) <= _rows(data)[part]
    assert sum(item["tokens"] for item in items["builtin_tools"]) == _rows(data)["builtin_tools"]
    # The next turn has the same items, and a lower total shrinks them with their row.
    assert _usage([call], previous=state, **options)[0]["rows"] == data["rows"]
    small = _usage([{**call, "usage": {"prompt_tokens": 101}}], previous=state, **options)[0]
    for row in small["rows"]:
        assert sum(item["tokens"] for item in row.get("items", [])) <= row["tokens"]


def test_a_row_names_at_most_50_items_and_the_last_holds_the_rest() -> None:
    """The rest has no name and stays last, also when it is the largest and the row shrinks later."""
    tools = [_tool(f"tool_{index}", 10 + index) for index in range(120)]
    call = _call(50_000, system=_ENGLISH, chat="go", tools=tools)
    data, state = _usage([call])
    later, _ = _usage([{**call, "usage": {"prompt_tokens": 3_000}}], previous=state)
    for event in (data, later):
        row = next(row for row in event["rows"] if row["id"] == "builtin_tools")
        assert len(row["items"]) == 50
        assert [item["name"] for item in row["items"]].index("") == 49
        assert row["items"][-1]["tokens"] > row["items"][0]["tokens"]
        assert sum(item["tokens"] for item in row["items"]) == row["tokens"]


def test_the_state_of_an_older_version_still_gives_its_rows() -> None:
    """A stored state without items or a count method stays valid while no tokenizer can count."""
    call = _call(10_000, system=_ENGLISH, chat="go", tools=[_tool("read_file", 90)])
    _, state = _usage([call], by_tokens=False)
    old = {key: value for key, value in state.items() if key not in ("items", "count_method")}
    data, _ = _usage([call], previous=old, by_tokens=False)
    assert data["count_method"] == "estimate"
    assert all("items" not in row for row in data["rows"])
    assert _rows(data) == _rows(_usage([call], previous=state, by_tokens=False)[0])


def test_claude_models_use_anthropics_tokenizer_on_every_route() -> None:
    """The model decides the tokenizer, not the route or the provider prefix."""
    managed, own_key, other = (
        _tokens(_HEBREW, model=model)
        for model in ("openrouter/anthropic/claude-opus-5.5", "anthropic/claude-opus-5-5", "openai/gpt-5.6")
    )
    assert managed == own_key != other


def test_a_stored_split_by_length_is_measured_again_by_tokens_once() -> None:
    """A state of an older version, or of a failed count, gives way to a token split, which later turns reuse."""
    call = _call(10_000, system=_ENGLISH, chat=_HEBREW)
    _, by_length = _usage([call], by_tokens=False)
    _, by_tokens = _usage([call], previous=by_length)
    assert by_tokens["parts"] != by_length["parts"]
    marked = {**by_tokens, "parts": {"system_prompt": 7}, "system_and_tools": 7}
    assert _usage([call], previous=marked)[1] == marked
    # A failed count keeps a split it already has, and its fingerprint, so nothing measures again.
    assert _usage([call], previous=marked, by_tokens=False)[1] == marked
    assert _usage([call], previous=by_length, by_tokens=False)[1] == by_length
    # After a slow count the old split also stays, but the next turns do not count it again.
    slow = _usage([call], previous=by_length, by_tokens=False, too_slow=True)[1]
    assert slow["parts"] == by_length["parts"]
    assert _usage([call], previous=slow)[1] == slow


def test_stored_parts_larger_than_the_total_shrink_to_it() -> None:
    """The rows sum to the provider's total also when it counts the same prompt lower on a later turn."""
    call = _call(10_000, system=_ENGLISH, chat="go")
    _, state = _usage([call])
    data, _ = _usage([{**call, "usage": {"prompt_tokens": 101}}], previous=state)
    assert sum(_rows(data).values()) == 101
    assert _rows(data)["messages"] == 0
    assert min(_rows(data).values()) >= 0


@pytest.mark.parametrize("problem", ["fails", "slow", "stopped"])
async def test_a_count_that_does_not_end_well_reports_by_text_length(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, problem: str
) -> None:
    """A broken or slow tokenizer, or a stop during the count, still gives both events, and no prompt text in the log.

    Args:
        monkeypatch: Replaces the tokenizer.
        caplog: The log.
        problem: What goes wrong.
    """
    counting, release = threading.Event(), threading.Event()

    def broken_counter(model: str, seconds: float) -> Any:
        """Fail, or block until the test ends.

        Args:
            model: Ignored.
            seconds: Ignored.

        Raises:
            ValueError: Always.
        """
        counting.set()
        if problem != "fails":
            release.wait(10)
        raise ValueError("cannot count: secret prompt")

    monkeypatch.setattr(token_count, "token_counter", broken_counter)
    monkeypatch.setattr(generalist, "_TOKEN_COUNT_SECONDS", 0.1 if problem == "slow" else 5)
    call = _call(10_000, system=_ENGLISH, chat=_HEBREW)
    options: dict[str, Any] = {
        "previous": None,
        "model": "openrouter/m1",
        "connector_names": set(),
        "skill_names": [],
        "skill_texts": [],
        "window": None,
        "max_output": None,
    }
    events: list[dict[str, Any]] = []
    report = asyncio.create_task(
        generalist._report_context_usage([call], emit=events.append, todo_counts={}, **options)
    )
    try:
        while not counting.is_set():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        if problem == "stopped":
            report.cancel()
        await asyncio.wait({report}, timeout=3)
        assert report.done()
        assert report.cancelled() == (problem == "stopped")
    finally:
        release.set()
    expected = generalist.turn_context_usage([call], **options, by_tokens=False, too_slow=problem == "slow")
    assert expected is not None
    assert [event["data"] for event in events] == [expected[0], {**expected[1], "todo": {}}]
    assert "secret prompt" not in caplog.text
    # Only a slow count is not tried again: each later turn of the chat would wait for it too.
    counting.clear()
    await generalist._report_context_usage(
        [call], emit=events.append, todo_counts={}, **{**options, "previous": events[1]["data"]}
    )
    assert counting.is_set() == (problem != "slow")


def test_a_count_ends_when_its_time_is_over() -> None:
    """The thread of a slow count stops by itself, and does not hold a worker."""
    count = token_count.token_counter("openrouter/m1", 0)
    with pytest.raises(TimeoutError):
        count([_ENGLISH])


def test_a_cut_emoji_does_not_break_the_count() -> None:
    """Text cut inside an emoji holds a lone surrogate, which Anthropic's tokenizer refuses."""
    assert _tokens("ok \ud83d", model="anthropic/claude-opus-5-5")[0] > 0


@pytest.mark.parametrize("custom", [False, True], ids=["default", "custom-cache-folder"])
def test_the_tokenizers_load_with_no_network(tmp_path: Path, custom: bool) -> None:
    """A new process with an empty cache loads both tokenizers from the installed packages.

    Args:
        tmp_path: The empty temporary folder of the process.
        custom: Whether LiteLLM's setting points tiktoken at that empty folder.
    """
    script = (
        "import socket\n"
        "def refuse(*args, **kwargs): raise SystemExit('network')\n"
        "socket.getaddrinfo = socket.create_connection = refuse\n"
        "from core.service_gateway.agents.token_count import token_counter\n"
        "print([token_counter(m, 60)(['hello world']) for m in ('gpt-5.6', 'claude-opus-5-5')])\n"
    )
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    for name in ("TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR", "CUSTOM_TIKTOKEN_CACHE_DIR"):
        env.pop(name, None)
    if custom:
        env["CUSTOM_TIKTOKEN_CACHE_DIR"] = str(tmp_path)
    command = [sys.executable, "-c", script]
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert done.stdout.strip() == "[2, 2]", done.stderr
    assert list(tmp_path.iterdir()) == []


def test_a_turn_with_no_usage_sends_no_event() -> None:
    """Cache hits and calls with no usage give no report."""
    assert _usage([]) is None
    assert _usage([{"messages": [], "tools": [], "usage": {}, "cost": None}]) is None


def test_an_unknown_window_sends_no_window_and_no_threshold() -> None:
    """A model with no known window gets a total and rows, but no window, threshold or buffer."""
    report = _usage([_call(1_000, system="s" * 1_000, chat="u" * 1_000)], window=None)
    assert report is not None
    data, _ = report
    assert data["context_window"] is None
    assert data["auto_compact_threshold"] is None
    assert data["buffer_tokens"] is None


def test_a_managed_model_with_no_probed_window_takes_litellms_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe item with no ``context_length`` falls back to LiteLLM's window and output cap; a probed one wins.

    Args:
        monkeypatch: Replaces LiteLLM's table and the live probe.
    """
    text_only = {"input_modalities": ["text"], "output_modalities": ["text"]}
    table = {"max_input_tokens": 131_072, "max_output_tokens": 8_192}
    cost = {
        "openrouter/acme/plain": {"mode": "chat", "litellm_provider": "openrouter", **table},
        "openrouter/acme/probed": {"mode": "chat", "litellm_provider": "openrouter", **table},
    }
    probe = {
        ("openrouter", None): {
            "acme/plain": {"id": "acme/plain", "architecture": text_only},
            "acme/probed": {"id": "acme/probed", "architecture": text_only, "context_length": 200_000},
        }
    }
    monkeypatch.setattr(litellm, "model_cost", cost)
    monkeypatch.setattr(litellm, "get_valid_models", list)
    monkeypatch.setattr(model_catalog, "_probe_all_providers", lambda: probe)

    by_value = {model.value: model for model in model_catalog.get_catalog().models}

    plain = by_value["openrouter/acme/plain"]
    assert (plain.max_input_tokens, plain.max_output_tokens) == (131_072, 8_192)
    assert by_value["openrouter/acme/probed"].max_input_tokens == 200_000


def test_an_openai_byok_model_takes_litellms_window_when_the_vendor_lists_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI's model API gives no window, so the BYOK model keeps LiteLLM's window and output cap.

    Args:
        monkeypatch: Replaces LiteLLM's table.
    """
    cost = {
        "gpt-test": {
            "mode": "chat",
            "litellm_provider": "openai",
            "supports_reasoning": True,
            "max_input_tokens": 400_000,
            "max_output_tokens": 128_000,
        }
    }
    monkeypatch.setattr(litellm, "model_cost", cost)

    static = model_catalog.get_byok_catalog().models
    served = model_catalog.narrow_models_to_served(
        "openai", static, {"gpt-test": {"id": "gpt-test", "object": "model"}}, byok_provider="openai"
    )

    [model] = served
    assert model.value == "openai/gpt-test"
    assert (model.max_input_tokens, model.max_output_tokens) == (400_000, 128_000)


def test_claude_categories_map_to_the_row_ids() -> None:
    """Matching categories get Skynet's ids; free space and deferred go; the buffer is apart; others stay snake_case."""
    rows, buffer_tokens = claude._context_rows(
        [
            {"name": "System prompt", "tokens": 3_000},
            {"name": "System tools", "tokens": 14_000},
            {"name": "MCP tools", "tokens": 2_000},
            {"name": "MCP tools", "tokens": 500, "isDeferred": True},
            {"name": "Custom agents", "tokens": 700},
            {"name": "Memory files", "tokens": 900},
            {"name": "Skills", "tokens": 400},
            {"name": "Messages", "tokens": 20_000},
            {"name": "Free space", "tokens": 120_000},
            {"name": "Autocompact buffer", "tokens": 33_000},
        ]
    )
    assert dict(rows) == {
        "system_prompt": 3_000,
        "builtin_tools": 14_000,
        "connector_tools": 2_000,
        "custom_agents": 700,
        "memory_files": 900,
        "skills": 400,
        "messages": 20_000,
    }
    assert buffer_tokens == 33_000


async def test_a_fake_get_context_usage_answer_gives_the_same_rows_in_the_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The CLI's context report, read after the result, becomes the usage's total, window, threshold, buffer and rows.

    Args:
        monkeypatch: Replaces the session's process and writer.
    """
    session = claude.ClaudeCodeSession()
    sent: list[dict[str, Any]] = []

    class _Stdin:
        """A stdin that stays open."""

        def is_closing(self) -> bool:
            """Report an open pipe.

            Returns:
                ``False``.
            """
            return False

        def close(self) -> None:
            """Accept the close at the end of the turn."""

    async def send(message: dict[str, Any]) -> None:
        """Record the request and queue the CLI's lines, then EOF.

        Args:
            message: The control request.
        """
        sent.append(message)
        answer = {
            "totalTokens": 41_000,
            "maxTokens": 200_000,
            "rawMaxTokens": 1_000_000,
            "autoCompactThreshold": 167_000,
            "categories": [
                {"name": "System prompt", "tokens": 3_000},
                {"name": "System tools", "tokens": 14_000},
                {"name": "Messages", "tokens": 24_000},
                {"name": "Free space", "tokens": 126_000},
                {"name": "Autocompact buffer", "tokens": 33_000},
            ],
        }
        other = {"type": "prompt_suggestion", "suggestion": "Next"}
        response = {"subtype": "success", "request_id": message["request_id"], "response": answer}
        session._early.extend(
            [json.dumps(other).encode(), json.dumps({"type": "control_response", "response": response}).encode(), b""]
        )

    monkeypatch.setattr(session, "_proc", type("Proc", (), {"stdin": _Stdin(), "returncode": None})())
    monkeypatch.setattr(session, "_send", send)
    session._usage = UsageUpdated(used_tokens=40_000, input_tokens=39_000, output_tokens=1_000, cost_usd=0.5)

    await session._ask_context_usage()
    events = await session._read_after_result("Hi", False, True)

    assert sent[0]["request"] == {"subtype": "get_context_usage"}
    usage = events[0]
    assert isinstance(usage, UsageUpdated)
    assert session._usage is usage
    assert events[1:] == [claude.PromptSuggestions(suggestions=("Next",))]
    payload = cli_turn.context_usage_payload(usage)
    assert payload == {
        "event": "context_usage",
        "data": {
            "count_method": "cli",
            "used_tokens": 41_000,
            "context_window": 200_000,
            "auto_compact_threshold": 167_000,
            "buffer_tokens": 33_000,
            "rows": [
                {"id": "system_prompt", "tokens": 3_000},
                {"id": "builtin_tools", "tokens": 14_000},
                {"id": "messages", "tokens": 24_000},
            ],
            "input_tokens": 39_000,
            "cached_input_tokens": None,
            "output_tokens": 1_000,
            "reasoning_tokens": None,
            "cost_usd": 0.5,
        },
    }
    assert not session._early


async def test_a_cli_that_lets_the_context_wait_run_out_is_not_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two unanswered ``get_context_usage`` waits in a row silence the CLI binary; one slow answer does not.

    Args:
        monkeypatch: Shortens the waits and replaces the session's process and writer.
    """
    monkeypatch.setattr(claude, "_CONTEXT_USAGE_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(claude, "_LIVE_SUGGESTION_SECONDS", 0.1)
    session = claude.ClaudeCodeSession()
    sent: list[dict[str, Any]] = []

    class _Stdin:
        """A stdin that stays open."""

        def is_closing(self) -> bool:
            """Report an open pipe.

            Returns:
                ``False``.
            """
            return False

    async def send(message: dict[str, Any]) -> None:
        """Record the request; the CLI never answers it.

        Args:
            message: The control request.
        """
        sent.append(message)

    proc: Any = type("Proc", (), {"stdin": _Stdin(), "stdout": asyncio.StreamReader(), "returncode": None})()
    monkeypatch.setattr(session, "_proc", proc)
    monkeypatch.setattr(session, "_send", send)
    monkeypatch.setattr(claude, "_silent_context_binaries", {})
    monkeypatch.setattr(claude, "_context_timeouts", {})
    monkeypatch.setattr(claude, "_late_context_requests", {})
    session._keep_key = ("kept",)
    session._binary = "/fake/claude"

    await session._ask_context_usage()
    assert await session._read_after_result("Hi", False, True) == []
    await session._ask_context_usage()
    assert len(sent) == 2
    assert await session._read_after_result("Hi", False, True) == []
    await session._ask_context_usage()
    assert [message["request"]["subtype"] for message in sent] == ["get_context_usage"] * 2
    if session._reader is not None:
        session._reader.cancel()

    # A cold start is a new session object; the same CLI binary is still not asked.
    cold = claude.ClaudeCodeSession()
    monkeypatch.setattr(cold, "_proc", proc)
    monkeypatch.setattr(cold, "_send", send)
    cold._binary = "/fake/claude"
    await cold._ask_context_usage()
    assert len(sent) == 2

    other = claude.ClaudeCodeSession()
    monkeypatch.setattr(other, "_proc", proc)
    monkeypatch.setattr(other, "_send", send)
    other._binary = "/other/claude"
    await other._ask_context_usage()
    assert len(sent) == 3


async def test_a_late_context_answer_takes_the_cli_off_the_silent_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """An answer to a timed-out ``get_context_usage`` shows the CLI answers, so later turns ask again.

    Args:
        monkeypatch: Replaces the module's timeout records and the session's writer.
    """
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        """Record the request.

        Args:
            message: The control request.
        """
        sent.append(message)

    monkeypatch.setattr(claude, "_silent_context_binaries", {"/fake/claude": time.monotonic()})
    monkeypatch.setattr(claude, "_context_timeouts", {"/fake/claude": 2})
    monkeypatch.setattr(claude, "_late_context_requests", {"old-id": "/fake/claude"})
    session = claude.ClaudeCodeSession()
    proc: Any = type("Proc", (), {"stdin": type("Stdin", (), {"is_closing": lambda self: False})()})()
    monkeypatch.setattr(session, "_proc", proc)
    monkeypatch.setattr(session, "_send", send)
    session._binary = "/fake/claude"

    late = {"type": "control_response", "response": {"subtype": "success", "request_id": "old-id", "response": {}}}
    assert await session._handle(late) == []
    assert claude._silent_context_binaries == {}
    assert claude._context_timeouts == {}
    assert claude._late_context_requests == {}
    await session._ask_context_usage()
    assert [message["request"]["subtype"] for message in sent] == ["get_context_usage"]


class _QuietStdin:
    """A stdin that stays open."""

    def is_closing(self) -> bool:
        """Report an open pipe.

        Returns:
            ``False``.
        """
        return False


def _quiet_session(monkeypatch: pytest.MonkeyPatch, sent: list[dict[str, Any]]) -> claude.ClaudeCodeSession:
    """Build a kept Claude session on ``/fake/claude`` whose CLI never answers ``get_context_usage``.

    Args:
        monkeypatch: Replaces the session's process and writer.
        sent: Gets each request the session sends.

    Returns:
        The session.
    """

    async def send(message: dict[str, Any]) -> None:
        """Record the request; the CLI never answers it.

        Args:
            message: The control request.
        """
        sent.append(message)

    session = claude.ClaudeCodeSession()
    proc: Any = type("Proc", (), {"stdin": _QuietStdin(), "stdout": asyncio.StreamReader(), "returncode": None})()
    monkeypatch.setattr(session, "_proc", proc)
    monkeypatch.setattr(session, "_send", send)
    session._keep_key = ("kept",)
    session._binary = "/fake/claude"
    return session


async def _ask_and_time_out(session: claude.ClaudeCodeSession) -> None:
    """Ask for the context report and let the wait run out.

    Args:
        session: The session to ask.
    """
    await session._ask_context_usage()
    assert await session._read_after_result("Hi", False, True) == []
    if session._reader is not None:
        session._reader.cancel()


async def test_timeouts_in_two_sessions_on_one_binary_silence_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """One timeout each in two sessions on one CLI binary silences it; a third session does not ask.

    Args:
        monkeypatch: Shortens the waits and resets the module's timeout records.
    """
    monkeypatch.setattr(claude, "_CONTEXT_USAGE_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(claude, "_LIVE_SUGGESTION_SECONDS", 0.1)
    monkeypatch.setattr(claude, "_silent_context_binaries", {})
    monkeypatch.setattr(claude, "_context_timeouts", {})
    monkeypatch.setattr(claude, "_late_context_requests", {})
    sent: list[dict[str, Any]] = []

    await _ask_and_time_out(_quiet_session(monkeypatch, sent))
    assert "/fake/claude" not in claude._silent_context_binaries
    await _ask_and_time_out(_quiet_session(monkeypatch, sent))
    assert "/fake/claude" in claude._silent_context_binaries

    await _quiet_session(monkeypatch, sent)._ask_context_usage()
    assert len(sent) == 2


async def test_the_silence_ends_after_its_time_limit_and_one_request_tries_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A binary silenced longer than the limit is asked once more; one more timeout silences it again.

    Args:
        monkeypatch: Shortens the waits and sets the module's timeout records.
    """
    monkeypatch.setattr(claude, "_CONTEXT_USAGE_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(claude, "_LIVE_SUGGESTION_SECONDS", 0.1)
    old = time.monotonic() - claude._CONTEXT_SILENCE_SECONDS
    monkeypatch.setattr(claude, "_silent_context_binaries", {"/fake/claude": old})
    monkeypatch.setattr(claude, "_context_timeouts", {"/fake/claude": 2})
    monkeypatch.setattr(claude, "_late_context_requests", {})
    sent: list[dict[str, Any]] = []

    await _ask_and_time_out(_quiet_session(monkeypatch, sent))
    assert len(sent) == 1
    assert claude._silent_context_binaries["/fake/claude"] > old

    await _quiet_session(monkeypatch, sent)._ask_context_usage()
    assert len(sent) == 1


def test_an_idle_state_change_after_the_result_is_idle_output() -> None:
    """The idle ``session_state_changed`` that the CLI sends after a result keeps the CLI; other lines do not."""

    def line(record: dict[str, Any]) -> bytes:
        """Encode one stdout line.

        Args:
            record: The message.

        Returns:
            Its JSON bytes.
        """
        return json.dumps(record).encode()

    idle = {"type": "system", "subtype": "session_state_changed", "state": "idle", "session_id": "s"}
    assert claude._is_idle_output(line(idle))
    assert claude._is_idle_output(line({"type": "prompt_suggestion", "suggestion": "Next"}))
    assert not claude._is_idle_output(line({**idle, "state": "running"}))
    assert not claude._is_idle_output(line({"type": "system", "subtype": "task_notification", "task_id": "t"}))
    assert not claude._is_idle_output(line({"type": "assistant", "message": {}}))
    assert not claude._is_idle_output(b"not json")


def test_a_gemini_byok_listing_keeps_the_output_limit() -> None:
    """Gemini's ``outputTokenLimit`` is stored as ``max_output_tokens``, as Anthropic's ``max_tokens`` is."""
    body = {
        "models": [
            {
                "name": "models/gemini-test",
                "supportedGenerationMethods": ["generateContent"],
                "inputTokenLimit": 1_048_576,
                "outputTokenLimit": 65_536,
            },
            {"name": "models/gemini-nolimit", "supportedGenerationMethods": ["generateContent"]},
        ]
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(model_catalog, "_fetch_json", lambda *_args: body)
        index = model_catalog.probe_byok_provider_models("gemini", "g-key")

    assert index is not None
    assert index["gemini-test"]["max_output_tokens"] == 65_536
    assert model_catalog._probe_item_max_output_tokens(index["gemini-test"]) == 65_536
    assert "max_output_tokens" not in index["gemini-nolimit"]


class _Provider:
    """A provider session that plays fixed events."""

    provider_id = "fake"

    def __init__(self, events: list[ProviderEvent]) -> None:
        """Keep the events.

        Args:
            events: The turn's events.
        """
        self.events = events

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Play the events.

        Args:
            config: Unused.
            prompt: Unused.

        Yields:
            The events.
        """
        for event in self.events:
            yield event


async def _never(_pending: dict[str, Any]) -> tuple[bool, str]:
    """Fail like an approval that must not happen.

    Args:
        _pending: Unused.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("no approval expected")


async def _stream(tmp_path: Path, events: list[ProviderEvent]) -> list[dict[str, Any]]:
    """Run one CLI turn over fixed provider events and collect the chat events.

    Args:
        tmp_path: The working folder.
        events: The provider's events.

    Returns:
        The chat stream events.
    """
    config = SessionConfig(
        model="m1",
        cwd=tmp_path,
        mode=ChatMode.AUTO,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="t"),
    )
    out: list[dict[str, Any]] = []
    provider: Any = _Provider(events)
    await cli_turn._stream_turn(provider, config, "hi", set(), out.append, _never)
    return out


async def test_a_codex_or_antigravity_usage_gives_one_total_with_no_rows(tmp_path: Path) -> None:
    """A CLI with only a total sends one event at the turn's end, from its last snapshot, with no rows.

    Args:
        tmp_path: The working folder.
    """
    events = await _stream(
        tmp_path,
        [
            UsageUpdated(1_000, context_window=258_000, input_tokens=900, output_tokens=100),
            TextDelta(text="done"),
            UsageUpdated(2_000, context_window=258_000, input_tokens=1_800, cached_input_tokens=500, output_tokens=200),
            TurnCompleted(resume_id=None, stop_reason="end_turn"),
        ],
    )
    usage = [event for event in events if event["event"] == "context_usage"]
    assert usage == [
        {
            "event": "context_usage",
            "data": {
                "used_tokens": 2_000,
                "context_window": 258_000,
                "auto_compact_threshold": None,
                "buffer_tokens": None,
                "rows": [],
                "input_tokens": 1_800,
                "cached_input_tokens": 500,
                "output_tokens": 200,
                "reasoning_tokens": None,
                "cost_usd": None,
                "turn_tokens": {
                    "input_tokens": 2_700,
                    # The first call did not report its cached part, so a sum would be only a part.
                    "cached_input_tokens": None,
                    "output_tokens": 300,
                    "reasoning_tokens": None,
                },
            },
        }
    ]


def test_the_turn_tokens_of_a_total_snapshot_are_not_added_twice() -> None:
    """A CLI that reports the whole turn's total replaces the calls before it."""
    call = UsageUpdated(1_000, input_tokens=900, cached_input_tokens=100, output_tokens=100, reasoning_tokens=40)
    assert cli_turn._turn_tokens([call, dataclasses.replace(call, input_tokens=950)]) == {
        "input_tokens": 1_850,
        "cached_input_tokens": 200,
        "output_tokens": 200,
        "reasoning_tokens": 80,
    }
    total = dataclasses.replace(call, input_tokens=1_850, turn_total=True)
    assert cli_turn._turn_tokens([call, total])["input_tokens"] == 1_850
    assert set(cli_turn._turn_tokens([]).values()) == {None}


def test_the_turn_tokens_cover_every_prompt_of_the_turn() -> None:
    """A second prompt adds to the first one's tokens; a kind that one prompt left out stays unknown."""
    out: list[dict[str, Any]] = []
    result = cli_turn._TurnResult(out.append)
    known = UsageUpdated(1_000, input_tokens=900, cached_input_tokens=0, output_tokens=100, reasoning_tokens=5)
    result.send(cli_turn._final_usage(known, None, [known]))
    result.add("one", TurnCompleted(resume_id=None, stop_reason="end_turn"))
    second = dataclasses.replace(known, reasoning_tokens=None)
    result.send(cli_turn._final_usage(second, None, [second]))
    assert [event["data"]["turn_tokens"] for event in out] == [
        {"input_tokens": 900, "cached_input_tokens": 0, "output_tokens": 100, "reasoning_tokens": 5},
        {"input_tokens": 1_800, "cached_input_tokens": 0, "output_tokens": 200, "reasoning_tokens": None},
    ]


async def test_a_cli_turn_with_no_usage_sends_no_event(tmp_path: Path) -> None:
    """A turn whose CLI reports no usage sends no ``context_usage`` event.

    Args:
        tmp_path: The working folder.
    """
    events = await _stream(tmp_path, [TextDelta(text="done"), TurnCompleted(resume_id=None, stop_reason="end_turn")])
    assert not [event for event in events if event["event"] == "context_usage"]


async def test_a_failed_cli_turn_sends_the_last_known_total(tmp_path: Path) -> None:
    """A stream that ends with no ``TurnCompleted`` still sends the CLI's last report.

    Args:
        tmp_path: The working folder.
    """
    events = await _stream(tmp_path, [UsageUpdated(3_000, context_window=200_000), TextDelta(text="part")])
    usage = [event["data"]["used_tokens"] for event in events if event["event"] == "context_usage"]
    assert usage == [3_000]


async def test_an_error_inside_a_cli_turn_still_sends_the_last_known_total(tmp_path: Path) -> None:
    """An exception that ends the turn's loop still sends the CLI's last report, once.

    Args:
        tmp_path: The working folder.
    """
    seen: list[bool] = []

    def on_event() -> None:
        """Fail on the second provider event.

        Raises:
            RuntimeError: On the second event.
        """
        seen.append(True)
        if len(seen) == 2:
            raise RuntimeError("boom")

    config = SessionConfig(
        model="m1",
        cwd=tmp_path,
        mode=ChatMode.AUTO,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="t"),
    )
    out: list[dict[str, Any]] = []
    provider: Any = _Provider([UsageUpdated(5_000, context_window=200_000), TextDelta(text="part")])
    with pytest.raises(RuntimeError):
        await cli_turn._stream_turn(provider, config, "hi", set(), out.append, _never, on_event=on_event)
    assert [event["data"]["used_tokens"] for event in out if event["event"] == "context_usage"] == [5_000]


async def test_a_stopped_cli_turn_sends_the_last_known_total(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stop after the CLI reported usage sends that report before the interrupt.

    Args:
        tmp_path: The working folder.
        monkeypatch: Shortens the wait after the interrupt.
    """
    monkeypatch.setattr(cli_turn, "_INTERRUPT_GRACE_SECONDS", 0.05)
    reported = asyncio.Event()
    interrupted: list[bool] = []

    class _Hanging(_Provider):
        """A provider that reports usage, then waits until the turn stops."""

        async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
            """Send one usage snapshot, then wait.

            Args:
                config: Unused.
                prompt: Unused.

            Yields:
                The usage snapshot.
            """
            yield UsageUpdated(4_000, context_window=200_000)
            reported.set()
            await asyncio.Event().wait()

        async def interrupt(self) -> None:
            """Record the interrupt."""
            interrupted.append(True)

    config = SessionConfig(
        model="m1",
        cwd=tmp_path,
        mode=ChatMode.AUTO,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="t"),
    )
    out: list[dict[str, Any]] = []
    provider: Any = _Hanging([])
    turn = asyncio.create_task(cli_turn._stream_turn(provider, config, "hi", set(), out.append, _never))
    await reported.wait()
    await asyncio.sleep(0)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert [event["data"]["used_tokens"] for event in out if event["event"] == "context_usage"] == [4_000]
    assert interrupted == [True]


def test_pi_gets_the_model_window_and_a_large_default_when_unknown(tmp_path: Path) -> None:
    """Pi's model entry carries the turn model's window, not a fixed 1M window.

    Args:
        tmp_path: The turn's folder.
    """
    for name in ("a", "b", "c"):
        (tmp_path / name).mkdir()
    known = json.loads((pi_bridge._write_agent_dir(tmp_path / "a", "http://x/v1", 128_000) / "models.json").read_text())
    entry = known["providers"][pi_bridge.PI_PROVIDER]["models"][0]
    assert entry["contextWindow"] == 128_000
    assert entry["maxTokens"] == 64_000

    small = json.loads((pi_bridge._write_agent_dir(tmp_path / "c", "http://x/v1", 32_000) / "models.json").read_text())
    small_entry = small["providers"][pi_bridge.PI_PROVIDER]["models"][0]
    assert small_entry["maxTokens"] == 16_000

    unknown = json.loads((pi_bridge._write_agent_dir(tmp_path / "b", "http://x/v1") / "models.json").read_text())
    assert unknown["providers"][pi_bridge.PI_PROVIDER]["models"][0]["contextWindow"] == 1_000_000


async def test_a_pi_tool_does_not_take_the_turn_window() -> None:
    """A tool call, where a nested turn can run, sees no window; the turn's own window stays set."""
    seen: list[int | None] = []

    class _Handlers:
        """Handlers that record the window a tool sees."""

        def tool_specs(self) -> list[dict[str, Any]]:
            """Return no tools.

            Returns:
                An empty list.
            """
            return []

        async def call_tool(self, name: str, args: dict[str, Any]) -> pi_bridge.ToolOutcome:
            """Record the window in the tool's context.

            Args:
                name: Unused.
                args: Unused.

            Returns:
                An empty outcome.
            """
            seen.append(pi_bridge.PI_CONTEXT_WINDOW.get())
            return pi_bridge.ToolOutcome(text="")

        async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
            """Answer nothing.

            Args:
                body: Unused.

            Yields:
                Nothing.
            """
            return
            yield ""

    token = pi_bridge.PI_CONTEXT_WINDOW.set(128_000)
    try:
        app = pi_bridge._BridgeApp(_Handlers(), "t")
        await asyncio.ensure_future(app._run_tool("read", {}))
        assert seen == [None]
        assert pi_bridge.PI_CONTEXT_WINDOW.get() == 128_000
    finally:
        pi_bridge.PI_CONTEXT_WINDOW.reset(token)


async def test_a_failing_context_report_does_not_hide_the_turns_own_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The report runs in the turn's ``finally``; its own failure is logged, so the turn's real error still shows.

    Args:
        monkeypatch: Fakes the MCP session, the Pi turn and the report.
    """

    @asynccontextmanager
    async def session(mcp_url: str, *, auth_header: str | None = None) -> AsyncGenerator[_Session]:
        """Yield an empty fake session.

        Args:
            mcp_url: Ignored.
            auth_header: Ignored.
        """
        yield _Session([])

    async def failing_turn(*_args: Any, **_kwargs: Any) -> str:
        """Fail as a broken model call would.

        Args:
            *_args: Ignored.
            **_kwargs: Ignored.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("the model call failed")

    def failing_report(*_args: Any, **_kwargs: Any) -> None:
        """Fail inside the report.

        Args:
            *_args: Ignored.
            **_kwargs: Ignored.

        Raises:
            ValueError: Always.
        """
        raise ValueError("bad usage")

    monkeypatch.setattr(generalist, "_mcp_session", session)
    monkeypatch.setattr(generalist, "run_react_turn_on_pi", failing_turn)
    monkeypatch.setattr(generalist, "turn_context_usage", failing_report)
    with pytest.raises(RuntimeError, match="the model call failed"):
        await generalist._drive_generalist_agent(
            mcp_url="http://unused/mcp/",
            wizard_state=WizardState(),
            chat_history=[],
            user_message="go",
            trust_mode="full_access",
            registry=ApprovalRegistry(),
            emit=lambda event: None,
            lm=_ScriptedLM([""]),
            reply_language="English",
            command_variables=True,
        )


async def test_a_stopped_pi_turn_still_emits_its_last_context_measure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Pi turn cancelled after a model call emits that call's ``context_usage`` and ``context_state``.

    A stop closes the chat stream, so the router does not read these events; it reads the
    kept ``context_state`` from the turn's :class:`~generalist.TurnContext` instead.

    Args:
        monkeypatch: Fakes the MCP session and the Pi turn.
    """
    called = asyncio.Event()

    @asynccontextmanager
    async def session(mcp_url: str, *, auth_header: str | None = None) -> AsyncGenerator[_Session]:
        """Yield an empty fake session.

        Args:
            mcp_url: Ignored.
            auth_header: Ignored.
        """
        yield _Session([])

    async def hanging_turn(_react: Any, _inputs: Any, lm: Any, **_kwargs: Any) -> str:
        """Record one model call, then wait until the turn stops.

        Args:
            _react: Ignored.
            _inputs: Ignored.
            lm: The turn's LM, whose history hook the turn wraps.
            **_kwargs: Ignored.

        Returns:
            Nothing; the wait never ends.
        """
        lm.update_history(
            {
                "messages": [{"role": "system", "content": "s" * 400}, {"role": "user", "content": "go"}],
                "kwargs": {},
                "usage": {"prompt_tokens": 1_200},
                "cost": 0.0,
            }
        )
        called.set()
        await asyncio.Event().wait()
        return ""

    events: list[dict[str, Any]] = []
    turn_context = generalist.TurnContext()
    monkeypatch.setattr(generalist, "_mcp_session", session)
    monkeypatch.setattr(generalist, "run_react_turn_on_pi", hanging_turn)
    task = asyncio.create_task(
        generalist._drive_generalist_agent(
            mcp_url="http://unused/mcp/",
            wizard_state=WizardState(),
            chat_history=[],
            user_message="go",
            trust_mode="full_access",
            registry=ApprovalRegistry(),
            emit=partial(generalist._keep_context_state, turn_context, events.append),
            lm=_ScriptedLM([""]),
            reply_language="English",
            context_window=100_000,
            todo_counts={"write": 2, "reminder": 5},
            command_variables=True,
        )
    )
    await asyncio.wait_for(called.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    names = [event["event"] for event in events]
    assert names[-2:] == ["context_usage", "context_state"]
    assert events[-2]["data"]["used_tokens"] == 1_200
    assert events[-2]["data"]["context_window"] == 100_000
    assert turn_context.state == events[-1]["data"]
    # The next turn counts on from here to the to-do list's next reminder.
    assert events[-1]["data"]["todo"] == {"write": 2, "reminder": 5}


async def test_a_stop_during_an_approval_poll_timeout_ends_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream close in the same loop step as an approval poll timeout still ends the turn (SKY-1334).

    On Python 3.12 the poll's ``asyncio.wait_for`` timeout cancels the turn
    task for a moment, so ``cancelling()`` is 1. A stop that took that as
    "already stopped" skipped its cancel, and the turn kept polling.

    Args:
        monkeypatch: Shortens the poll and replaces the LM and the turn driver.
    """
    monkeypatch.setattr(generalist, "_DURABLE_POLL_SECONDS", 0.05)
    monkeypatch.setattr(generalist, "build_turn_lm", lambda _config: None)
    registry = ApprovalRegistry()
    turn_context = generalist.TurnContext()

    async def drive(**kwargs: Any) -> str:
        """Send one text event, then wait for an approval that never comes.

        Args:
            **kwargs: The driver's arguments.

        Returns:
            The decision, as text.
        """
        kwargs["emit"]({"event": "message_patch", "data": {"chunk": "Working"}})
        return str(await registry.wait_for_decision("call", asyncio.get_running_loop().create_future()))

    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    stream = generalist.run_generalist_agent(
        wizard_state={},
        chat_history=[],
        user_message="hi",
        approval_registry=registry,
        turn_context=turn_context,
        command_variables=True,
    )
    assert (await anext(stream))["event"] == "message_patch"
    task = turn_context.task
    assert task is not None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 1
    closed = asyncio.Event()
    seen: list[int] = []

    def close_at_poll_timeout() -> None:
        """Close the stream in the loop step where the poll timeout cancels the turn.

        Python 3.11's ``wait_for`` does not cancel the turn task, so there the
        stream closes at the deadline.
        """
        if task.cancelling() or loop.time() > deadline:
            seen.append(task.cancelling())
            # aclose() runs the stream's ``finally`` in its first step, as a closed response does.
            closing: Any = stream.aclose()
            with suppress(StopIteration):
                closing.send(None)
            closed.set()
            return
        loop.call_soon(close_at_poll_timeout)

    loop.call_soon(close_at_poll_timeout)
    await closed.wait()
    try:
        await asyncio.wait({task}, timeout=1)
        assert task.done(), f"the turn kept running (cancelling() was {seen})"
        assert task.cancelled()
    finally:
        task.cancel()


def test_parallel_first_counts_load_the_tokenizer_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turns that end together share one load of the tokenizer file."""
    loads: list[str] = []

    def slow_encoding(name: str, **_kwargs: Any) -> Any:
        """Record a load that is slow enough for the other threads to reach it."""
        loads.append(name)
        time.sleep(0.1)
        return object()

    monkeypatch.setattr(token_count.tiktoken, "Encoding", slow_encoding)
    token_count._encoder.cache_clear()
    try:
        threads = [threading.Thread(target=token_count.token_counter, args=("openai/gpt-5", 5)) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        token_count._encoder.cache_clear()
    assert loads == ["o200k_base"]
