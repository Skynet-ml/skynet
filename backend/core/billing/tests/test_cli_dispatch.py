"""Tests for the subscription dispatcher: answer shape, caps, fallback, concurrency and streaming."""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core import config
from core.billing import cli_dispatch, cli_runners
from core.billing.budgets import BudgetService
from core.billing.cli_dispatch import CliDispatcher, local_subscription_route
from core.billing.operation_pricing import ChargePolicy, UnpricedOperationError, operation_quote
from core.billing.pricing import TokenPrices, save_run_prices
from core.billing.run_usage import aggregate, load_records
from core.billing.runtime import BudgetRuntime, PaidResult
from core.billing.signals import BudgetReached
from core.billing.tests.test_cli_runners import (
    CLAUDE_SUCCESS,
    CODEX_TURN,
    calls,
    claude_delta,
    emitting,
    fake_app_server,
    fake_cli,
    local_settings,
    printing,
    requests,
    waiting_for,
)
from core.local import cli_quota
from core.local.cli_catalog import CLI_MODELS, CliProvider
from core.local.cli_probe import read_cli_limits, write_cli_limit
from core.storage.models import Base, BillingCustomerModel

MODEL = "anthropic/claude-haiku-5.5"
PRICES = TokenPrices(prompt=1e-6, completion=5e-6, cache_read=1e-7, cache_write=1.25e-6)
REQUEST = {"model": MODEL, "messages": [{"role": "user", "content": "ping"}]}
CAPPED = "print('Claude AI usage limit reached|1893456000')\nsys.exit(1)"


@pytest.fixture(autouse=True)
def _fixture_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """Price every model at fixed list prices and skip the back-off waits."""
    monkeypatch.setattr(cli_dispatch, "_list_prices", lambda model: PRICES)
    monkeypatch.setattr(cli_dispatch, "_sleep", lambda seconds: None)
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.setenv(key, "parent-secret")


def _body(result) -> dict:
    """Return a JSON answer body."""
    return json.loads(result.body)


def test_chat_completion_has_the_openai_shape_and_list_price(tmp_path: Path) -> None:
    """Answer in the chat completion shape with each token kind priced at its own list price."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    result = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )
    assert result.status == 200
    body = _body(result)
    assert body["object"] == "chat.completion"
    assert body["model"] == MODEL
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "pong"}
    usage = body["usage"]
    prompt_tokens = 2 + 2275 + 649
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (prompt_tokens, 4)
    # The fixture's writes are 1-hour writes, which Anthropic bills at twice the input rate.
    expected = 2 * 1e-6 + 2275 * 2e-6 + 649 * 1e-7 + 4 * 5e-6
    assert usage["cost"] == pytest.approx(expected)
    assert usage["token_source"] == "subscription"
    assert usage["cli_provider"] == "claude"
    assert usage["model_ms"] == 1326
    assert (usage["cache_read_tokens"], usage["cache_write_5m_tokens"], usage["cache_write_1h_tokens"]) == (
        649,
        0,
        2275,
    )
    [call] = calls(tmp_path, "claude")
    assert "--bare" not in call["argv"]
    assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY"} & set(call["env"])


def test_cap_answers_429_and_records_the_reset(tmp_path: Path) -> None:
    """Answer a capped call with 429 and its reset time, and write cli_limits.json."""
    fake_cli(tmp_path, "claude", CAPPED)
    settings = local_settings(tmp_path)
    result = CliDispatcher(None, "claude", MODEL, "judge", settings).dispatch("/chat/completions", REQUEST)
    assert result.status == 429
    error = _body(result)["error"]
    assert error["code"] == "subscription.rate_limited"
    assert error["provider"] == "claude"
    assert error["reset_at"] == datetime.fromtimestamp(1893456000, UTC).isoformat()
    assert (tmp_path / "state" / "cli_limits.json").exists()
    assert datetime.fromisoformat(read_cli_limits(settings)["claude"]["reset_at"]) == datetime.fromtimestamp(
        1893456000, UTC
    )


def test_recorded_cap_skips_the_cli_until_it_resets(tmp_path: Path) -> None:
    """Do not start a CLI whose recorded cap is still in force."""
    fake_cli(tmp_path, "claude", CAPPED)
    settings = local_settings(tmp_path)
    dispatcher = CliDispatcher(None, "claude", MODEL, "judge", settings)
    dispatcher.dispatch("/chat/completions", REQUEST)
    assert dispatcher.dispatch("/chat/completions", REQUEST).status == 429
    assert len(calls(tmp_path, "claude")) == 1


def test_cap_evidence_says_whether_a_cli_started(tmp_path: Path) -> None:
    """Mark a 429 that a saved cap answered as not dispatched; a CLI's own 429 has no mark."""
    fake_cli(tmp_path, "claude", CAPPED)
    dispatcher = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path))
    _, ran = dispatcher._answer("/chat/completions", REQUEST)
    _, skipped = dispatcher._answer("/chat/completions", REQUEST)
    assert (ran["status"], "dispatched" in ran) == (429, False)
    assert (skipped["status"], skipped["dispatched"]) == (429, False)
    assert len(calls(tmp_path, "claude")) == 1


def test_cap_evidence_names_the_cli_that_ran(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Credit a 429 to the CLI that ran, not to a later fallback that its saved cap skipped."""
    fake_cli(tmp_path, "claude", CAPPED)
    monkeypatch.setattr(cli_dispatch, "cli_model_arg", lambda provider, model, **kwargs: model)
    settings = local_settings(tmp_path, cli_fallback_order="claude,codex")
    cli_dispatch.write_cli_limit(settings, "codex", datetime(2099, 1, 1, tzinfo=UTC), "codex is capped")
    _, evidence = CliDispatcher(None, "claude", MODEL, "judge", settings)._answer("/chat/completions", REQUEST)
    assert (evidence["status"], evidence["cli"], "dispatched" in evidence) == (429, "claude", False)
    assert "capped_runs" not in evidence
    assert len(calls(tmp_path, "claude")) == 1


def test_evidence_lists_a_capped_cli_that_ran_before_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the capped first CLI in ``capped_runs`` when a fallback CLI answers."""
    fake_cli(tmp_path, "claude", CAPPED)
    fake_app_server(tmp_path, emitting(*CODEX_TURN))
    monkeypatch.setattr(cli_dispatch, "cli_model_arg", lambda provider, model, **kwargs: model)
    settings = local_settings(tmp_path, cli_fallback_order="claude,codex")
    _, evidence = CliDispatcher(None, "claude", MODEL, "judge", settings)._answer("/chat/completions", REQUEST)
    assert (evidence["status"], evidence["cli"], evidence["capped_runs"]) == (200, "codex", ["claude"])


def test_evidence_marks_a_fallback_cli_that_is_not_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing fallback CLI never started: the row keeps the capped CLI that ran."""
    fake_cli(tmp_path, "claude", CAPPED)
    monkeypatch.setattr(cli_dispatch, "cli_model_arg", lambda provider, model, **kwargs: model)
    settings = local_settings(tmp_path, cli_fallback_order="claude,codex")
    _, evidence = CliDispatcher(None, "claude", MODEL, "judge", settings)._answer("/chat/completions", REQUEST)
    assert (evidence["status"], evidence["cli"], evidence["dispatched"]) == (502, "codex", False)
    assert evidence["capped_runs"] == ["claude"]


def test_fallback_order_that_names_droid_skips_it(tmp_path: Path) -> None:
    """Skip droid in a saved fallback order: it is not a runner, so it never starts."""
    fake_cli(tmp_path, "claude", CAPPED)
    fake_cli(tmp_path, "droid", "raise SystemExit('droid must not run')")
    settings = local_settings(tmp_path, cli_fallback_order="claude,droid")
    result = CliDispatcher(None, "claude", MODEL, "judge", settings).dispatch("/chat/completions", REQUEST)
    assert result.status == 429
    assert calls(tmp_path, "droid") == []


def test_fallback_skips_a_cli_without_the_model(tmp_path: Path) -> None:
    """Skip codex, which cannot run a Claude model, and report the cap."""
    fake_cli(tmp_path, "claude", CAPPED)
    fake_cli(tmp_path, "codex", "raise SystemExit('codex must not run')")
    settings = local_settings(tmp_path, cli_fallback_order="claude,codex")
    result = CliDispatcher(None, "claude", MODEL, "judge", settings).dispatch("/chat/completions", REQUEST)
    assert result.status == 429
    assert calls(tmp_path, "codex") == []


def test_transient_failure_is_retried(tmp_path: Path) -> None:
    """Retry an overloaded call and answer from the retry."""
    marker = tmp_path / "failed-once"
    fake_cli(
        tmp_path,
        "claude",
        f"marker = {str(marker)!r}\n"
        "if not os.path.exists(marker):\n"
        "    open(marker, 'w').close()\n"
        "    sys.stderr.write('API Error: 529 overloaded')\n"
        "    sys.exit(1)\n"
        f"{printing(CLAUDE_SUCCESS)}",
    )
    result = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )
    assert result.status == 200
    assert len(calls(tmp_path, "claude")) == 2


def test_chat_completion_carries_the_cli_thinking(tmp_path: Path) -> None:
    """Return the thinking a non-stream call's CLI streams as ``reasoning_content`` (SKY-774)."""
    thinking = [claude_delta("thinking", "Plan"), claude_delta("thinking", "ning"), claude_delta("text", "pong")]
    fake_cli(tmp_path, "claude", "\n".join(printing(event) for event in [*thinking, CLAUDE_SUCCESS]))
    result = CliDispatcher(None, "claude", MODEL, "agent", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )
    assert result.status == 200
    assert _body(result)["choices"][0]["message"] == {
        "role": "assistant",
        "content": "pong",
        "reasoning_content": "Planning",
    }


def test_retry_drops_the_failed_attempt_thinking(tmp_path: Path) -> None:
    """Keep only the thinking of the attempt that answers, not of a transient failure before it."""
    marker = tmp_path / "failed-once"
    fake_cli(
        tmp_path,
        "claude",
        f"marker = {str(marker)!r}\n"
        "if not os.path.exists(marker):\n"
        "    open(marker, 'w').close()\n"
        f"    {printing(claude_delta('thinking', 'Lost'))}\n"
        "    sys.stdout.flush()\n"
        "    sys.stderr.write('API Error: 529 overloaded')\n"
        "    sys.exit(1)\n"
        f"{printing(claude_delta('thinking', 'Kept'))}\n"
        f"{printing(CLAUDE_SUCCESS)}",
    )
    result = CliDispatcher(None, "claude", MODEL, "agent", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )
    assert result.status == 200
    assert len(calls(tmp_path, "claude")) == 2
    assert _body(result)["choices"][0]["message"]["reasoning_content"] == "Kept"


def test_fallback_drops_the_capped_cli_thinking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep only the fallback CLI's thinking when the first CLI thinks and then hits its cap."""
    fake_cli(tmp_path, "claude", f"{printing(claude_delta('thinking', 'Lost'))}\nsys.stdout.flush()\n{CAPPED}")
    think = {"method": "item/reasoning/textDelta", "params": {"itemId": "rs_1", "contentIndex": 0, "delta": "Kept"}}
    fake_app_server(tmp_path, emitting(think, *CODEX_TURN))
    monkeypatch.setattr(cli_dispatch, "cli_model_arg", lambda provider, model, **kwargs: model)
    settings = local_settings(tmp_path, cli_fallback_order="claude,codex")
    result, evidence = CliDispatcher(None, "claude", MODEL, "agent", settings)._answer("/chat/completions", REQUEST)
    assert (evidence["status"], evidence["cli"], evidence["capped_runs"]) == (200, "codex", ["claude"])
    assert _body(result)["choices"][0]["message"]["reasoning_content"] == "Kept"


def test_timeout_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer a timed-out call with 502 after one attempt, so a hung CLI holds a slot once."""
    fake_cli(tmp_path, "claude", "time.sleep(30)")
    real_start = cli_runners._start
    starts: list[str] = []

    def counting_start(provider: str, *args: Any) -> Any:
        """Count one CLI process start, then start the process.

        Args:
            provider: The CLI.
            *args: The other arguments of the real start.

        Returns:
            The running process.
        """
        starts.append(provider)
        return real_start(provider, *args)

    # The fake CLI logs its call only after Python starts; on a loaded machine
    # the timeout can kill it first, so its log cannot count the starts.
    monkeypatch.setattr(cli_runners, "_start", counting_start)
    settings = local_settings(tmp_path, cli_call_timeout_seconds=0.5)
    result = CliDispatcher(None, "claude", MODEL, "judge", settings).dispatch("/chat/completions", REQUEST)
    assert result.status == 502
    assert _body(result)["error"]["message"] == "claude timed out"
    assert starts == ["claude"]


def test_messages_request_answers_in_the_anthropic_shape(tmp_path: Path) -> None:
    """Answer an Anthropic messages call, with its system text and tool turns in the prompt."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    request = {
        "model": MODEL,
        "max_tokens": 16,
        "system": [{"type": "text", "text": "Be brief."}],
        "messages": [
            {"role": "user", "content": "ping"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "look", "input": {"q": 1}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "seen"}]},
        ],
    }
    result = CliDispatcher(None, "claude", MODEL, "optimization", local_settings(tmp_path)).dispatch(
        "/messages", request
    )
    assert result.status == 200
    body = _body(result)
    assert (body["type"], body["role"], body["stop_reason"]) == ("message", "assistant", "end_turn")
    assert body["content"] == [{"type": "text", "text": "pong"}]
    assert body["usage"]["input_tokens"] == 2 + 2275 + 649
    assert body["usage"]["output_tokens"] == 4
    assert body["usage"]["token_source"] == "subscription"
    [call] = calls(tmp_path, "claude")
    prompt = "".join(block["text"] for block in json.loads(call["stdin"])["message"]["content"])
    for text in ("Be brief.", "ping", '"name": "look"', "Tool result: seen"):
        assert text in prompt


def test_messages_stream_answers_anthropic_events(tmp_path: Path) -> None:
    """Answer a streamed messages call with the Anthropic event sequence."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    request = {"model": MODEL, "max_tokens": 16, "stream": True, "messages": [{"role": "user", "content": "ping"}]}
    result = CliDispatcher(None, "claude", MODEL, "optimization", local_settings(tmp_path)).dispatch(
        "/messages", request
    )
    assert result.content_type == "text/event-stream"
    blocks = [block.split("\n") for block in result.body.decode().split("\n\n") if block]
    names = [lines[0].removeprefix("event: ") for lines in blocks]
    assert names == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    data = [json.loads(lines[1].removeprefix("data: ")) for lines in blocks]
    assert data[2]["delta"] == {"type": "text_delta", "text": "pong"}
    assert data[4]["usage"]["output_tokens"] == 4


def test_final_failure_answers_502(tmp_path: Path) -> None:
    """Answer a failed call with 502 and the CLI's short reason."""
    fake_cli(tmp_path, "claude", "sys.stderr.write('Invalid model name')\nsys.exit(1)")
    result = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )
    assert result.status == 502
    assert _body(result)["error"]["code"] == "subscription.cli_failed"
    assert len(calls(tmp_path, "claude")) == 1


def test_third_concurrent_call_waits_for_a_slot(tmp_path: Path) -> None:
    """Run at most two calls at once when ``cli_max_concurrency`` is 2."""
    fake_cli(tmp_path, "claude", f"time.sleep(0.6)\n{printing(CLAUDE_SUCCESS)}")
    dispatcher = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path, cli_max_concurrency=2))
    finished: list[float] = []
    started = time.monotonic()

    def call() -> None:
        """Make one call and record when it ended."""
        assert dispatcher.dispatch("/chat/completions", REQUEST).status == 200
        finished.append(time.monotonic() - started)

    threads = [threading.Thread(target=call) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    finished.sort()
    assert len(finished) == 3
    assert finished[2] - finished[0] >= 0.5


def test_stream_answers_valid_sse(tmp_path: Path) -> None:
    """Answer ``stream: true`` with JSON chunks, usage on the last one, and ``[DONE]``."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    dispatcher = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path))
    result = dispatcher.dispatch("/chat/completions", {**REQUEST, "stream": True})
    assert result.status == 200
    assert result.content_type == "text/event-stream"
    events = [line.removeprefix("data: ") for line in result.body.decode().split("\n\n") if line]
    assert events[-1] == "[DONE]"
    chunks = [json.loads(event) for event in events[:-1]]
    assert "".join(chunk["choices"][0]["delta"].get("content", "") for chunk in chunks) == "pong"
    assert chunks[-1]["usage"]["token_source"] == "subscription"


def test_schema_request_reaches_the_cli(tmp_path: Path) -> None:
    """Pass a ``json_schema`` response format to the CLI as its schema."""
    fake_cli(tmp_path, "claude", printing({**CLAUDE_SUCCESS, "structured_output": {"ok": True}}))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    request = {**REQUEST, "response_format": {"type": "json_schema", "json_schema": {"name": "x", "schema": schema}}}
    result = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", request
    )
    assert json.loads(_body(result)["choices"][0]["message"]["content"]) == {"ok": True}
    [call] = calls(tmp_path, "claude")
    assert json.loads(call["argv"][call["argv"].index("--json-schema") + 1]) == schema


def test_turn_effort_reaches_the_cli(tmp_path: Path) -> None:
    """Run a turn at the effort its request carries, and ignore a value that is no level."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    model = "anthropic/claude-opus-5.5"
    request = {**REQUEST, "model": model}
    dispatcher = CliDispatcher(None, "claude", model, "agent", local_settings(tmp_path))
    dispatcher.dispatch("/chat/completions", {**request, cli_dispatch.CLI_EFFORT_KEY: "max"})
    dispatcher.dispatch("/chat/completions", {**request, cli_dispatch.CLI_EFFORT_KEY: {"effort": "high"}})
    dispatcher.dispatch("/chat/completions", {**request, cli_dispatch.CLI_EFFORT_KEY: "minimal"})
    dispatcher.dispatch("/chat/completions", {**request, "reasoning_effort": "low"})
    first, *rest = calls(tmp_path, "claude")
    assert first["argv"][first["argv"].index("--effort") + 1] == "max"
    assert all("--effort" not in call["argv"] for call in rest)


def test_removed_slug_runs_with_the_default_model_effort_and_usage(tmp_path: Path) -> None:
    """Run a stored removed slug as the CLI default: its effort reaches the CLI and usage names the default."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    removed = "anthropic/claude-sonnet-4.5"
    default = next(iter(CLI_MODELS["claude"]))
    dispatcher = CliDispatcher(None, "claude", removed, "agent", local_settings(tmp_path, cli_fallback_order=""))
    assert dispatcher.model == default
    request = {**REQUEST, "model": removed, cli_dispatch.CLI_EFFORT_KEY: "xhigh"}
    _, evidence = dispatcher._answer("/chat/completions", request)
    dispatcher.dispatch("/chat/completions", request)
    assert evidence["model"] == default
    efforts = [call["argv"][call["argv"].index("--effort") + 1] for call in calls(tmp_path, "claude")]
    assert efforts == ["xhigh", "xhigh"]


@pytest.mark.parametrize(
    ("cli", "model", "effort", "sent"),
    [
        ("claude", "anthropic/claude-opus-4.7", "xhigh", "xhigh"),
        ("claude", "anthropic/claude-sonnet-4.6", "max", "max"),
        ("claude", "anthropic/claude-sonnet-4.6", "xhigh", None),
        ("claude", "anthropic/claude-opus-4.5", "high", "high"),
        ("claude", "anthropic/claude-opus-4.5", "max", "high"),
        ("codex", "openai/gpt-6.1-sol", "max", "max"),
        ("codex", "openai/gpt-6.1-sol", "ultra", "max"),
        ("codex", "openai/gpt-6-luna", "ultra", "max"),
        ("codex", "openai/gpt-6.1-sol", "ultracode", "max"),
        ("claude", "anthropic/claude-opus-5.5", "ultracode", "max"),
        ("claude", "anthropic/claude-sonnet-4.6", "ultracode", "max"),
        ("claude", "anthropic/claude-opus-5.5", "ultra", "max"),
        ("claude", "anthropic/claude-opus-4.5", "ultracode", "high"),
    ],
)
def test_turn_effort_follows_the_model_levels(
    cli: str, model: str, effort: str, sent: str | None, tmp_path: Path
) -> None:
    """Send only a level the model takes on its CLI, map Max or a retired level to its top, and drop any other.

    Args:
        cli: The CLI the turn runs on.
        model: The turn's catalog slug.
        effort: The picked level.
        sent: The level the CLI gets, or ``None`` when the dispatcher drops it.
        tmp_path: Holds the fake CLI and its call log.
    """
    if cli == "claude":
        fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    else:
        fake_app_server(tmp_path, emitting(*CODEX_TURN))
    settings = local_settings(tmp_path, cli_fallback_order="")
    CliDispatcher(None, cli, model, "agent", settings).dispatch(
        "/chat/completions", {**REQUEST, "model": model, cli_dispatch.CLI_EFFORT_KEY: effort}
    )
    if cli == "claude":
        [call] = calls(tmp_path, "claude")
        got = call["argv"][call["argv"].index("--effort") + 1] if "--effort" in call["argv"] else None
    else:
        [turn] = (message for message in requests(tmp_path) if message.get("method") == "turn/start")
        got = turn["params"].get("effort")
    assert got == sent


@pytest.mark.parametrize(
    ("cli", "model", "fast", "sent"),
    [
        ("claude", "anthropic/claude-opus-5.5", True, True),
        ("claude", "anthropic/claude-opus-4.7", True, False),
        ("claude", "anthropic/claude-opus-5.5", "yes", False),
        ("claude", "anthropic/claude-opus-5.5", None, False),
        ("codex", "openai/gpt-5.6-luna", True, True),
        ("codex", "openai/gpt-5.6-luna", 1, False),
    ],
)
def test_turn_fast_mode_follows_the_model(cli: str, model: str, fast: Any, sent: bool, tmp_path: Path) -> None:
    """Send fast mode only when the request asks with ``True`` and the model takes it.

    Args:
        cli: The CLI the turn runs on.
        model: The turn's catalog slug.
        fast: The request's fast value.
        sent: Whether the CLI gets fast mode.
        tmp_path: Holds the fake CLI and its call log.
    """
    if cli == "claude":
        fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    else:
        fake_app_server(tmp_path, emitting(*CODEX_TURN))
    settings = local_settings(tmp_path, cli_fallback_order="")
    CliDispatcher(None, cli, model, "agent", settings).dispatch(
        "/chat/completions", {**REQUEST, "model": model, cli_dispatch.CLI_FAST_KEY: fast}
    )
    if cli == "claude":
        [call] = calls(tmp_path, "claude")
        argv = call["argv"]
        got = "--fast-mode" in argv and argv[argv.index("--fast-mode") + 1] == "on"
    else:
        [turn] = (message for message in requests(tmp_path) if message.get("method") == "turn/start")
        got = turn["params"].get("serviceTier") == "priority"
    assert got is sent


def test_side_call_ignores_the_turn_effort(tmp_path: Path) -> None:
    """Keep a thinking label at no effort and no fast mode, because it runs without thinking."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    model = "anthropic/claude-opus-5.5"
    CliDispatcher(None, "claude", model, cli_dispatch.THINKING_LABEL_ROLE, local_settings(tmp_path)).dispatch(
        "/chat/completions",
        {**REQUEST, "model": model, cli_dispatch.CLI_EFFORT_KEY: "max", cli_dispatch.CLI_FAST_KEY: True},
    )
    [call] = calls(tmp_path, "claude")
    assert "--effort" not in call["argv"]
    assert "--fast-mode" not in call["argv"]


def test_agent_steps_share_one_empty_working_directory() -> None:
    """Run every step in the same empty directory, because the CLI puts the path ahead of the prompt."""
    first = cli_dispatch._step_cwd()
    assert cli_dispatch._step_cwd() == first
    assert first.is_dir()
    assert not any(first.iterdir())


def test_deleted_step_directory_is_made_again() -> None:
    """Give an existing empty directory after something deletes the cached one, so the CLI can start."""
    first = cli_dispatch._step_cwd()
    first.rmdir()
    again = cli_dispatch._step_cwd()
    assert again.is_dir()
    assert not any(again.iterdir())
    assert cli_dispatch._step_cwd() == again


def test_agent_step_marks_its_system_turn_for_the_cache(tmp_path: Path) -> None:
    """Mark the rendered system turn, which agent steps repeat, as claude's cache prefix."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    step = [
        {"role": "system", "content": "Instructions and tools."},
        {"role": "user", "content": "Which models?"},
        {"role": "assistant", "content": "I will look."},
    ]
    request = {**REQUEST, "messages": step}
    assert cli_dispatch.cache_prefix(request) == "### System\nInstructions and tools."
    assert cli_dispatch.render_prompt(request).startswith(cli_dispatch.cache_prefix(request) + "\n\n")
    assert cli_dispatch.cache_prefix(REQUEST) == ""
    assert cli_dispatch.cache_prefix({**REQUEST, "messages": step[1:]}) == ""
    result = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", request
    )
    assert result.status == 200
    [call] = calls(tmp_path, "claude")
    blocks = json.loads(call["stdin"])["message"]["content"]
    assert blocks[0]["text"] == "### System\nInstructions and tools."
    assert "cache_control" in blocks[0]


def test_other_paths_and_models_are_refused(tmp_path: Path) -> None:
    """Refuse another model, and answer 422 for a protocol a CLI cannot serve."""
    dispatcher = CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path))
    assert dispatcher.dispatch("/embeddings", REQUEST).status == 422
    assert dispatcher.dispatch("/responses", REQUEST).status == 422
    with pytest.raises(UnpricedOperationError):
        dispatcher.dispatch("/chat/completions", {**REQUEST, "model": "anthropic/claude-opus-4.5"})


def test_outside_local_mode_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a subscription route when local mode is off."""
    with pytest.raises(UnpricedOperationError):
        CliDispatcher(None, "claude", MODEL, "judge", local_settings(tmp_path, local_mode=False))
    monkeypatch.setattr(config.settings, "local_mode", False)
    with pytest.raises(UnpricedOperationError):
        local_subscription_route(MODEL, "claude", "agent")


def test_unmapped_model_is_refused(tmp_path: Path) -> None:
    """Refuse a model the CLI cannot run."""
    with pytest.raises(UnpricedOperationError):
        CliDispatcher(None, "codex", MODEL, "judge", local_settings(tmp_path))


def test_local_route_serves_an_openai_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve API-side agents on a loopback route that needs its own token."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    monkeypatch.setattr(config, "settings", local_settings(tmp_path))
    monkeypatch.setattr(cli_dispatch, "_gateway", None)
    route = local_subscription_route(MODEL, "claude", "agent")
    assert local_subscription_route(MODEL, "claude", "agent")["token"] == route["token"]
    with httpx.Client(trust_env=False) as client:
        answer = client.post(
            f"{route['url']}/chat/completions", json=REQUEST, headers={"Authorization": f"Bearer {route['token']}"}
        )
        refused = client.post(f"{route['url']}/chat/completions", json=REQUEST, headers={"Authorization": "Bearer x"})
    assert answer.status_code == 200
    assert answer.json()["choices"][0]["message"]["content"] == "pong"
    assert refused.status_code == 401


def _stream_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behavior: str) -> dict[str, str]:
    """Return a fresh loopback route whose claude is a fake script running ``behavior``.

    Args:
        tmp_path: The test's directory.
        monkeypatch: Resets the process-wide gateway and settings after the test.
        behavior: The fake CLI's Python statements.

    Returns:
        The route.
    """
    fake_cli(tmp_path, "claude", behavior)
    monkeypatch.setattr(config, "settings", local_settings(tmp_path))
    monkeypatch.setattr(cli_dispatch, "_gateway", None)
    return local_subscription_route(MODEL, "claude", "agent")


def test_local_route_streams_thinking_and_answer_while_the_cli_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Send thinking as ``reasoning_content`` and the answer in more than one chunk before claude exits."""
    marker = tmp_path / "seen"
    events = [claude_delta("thinking", "Planning"), claude_delta("text", "po")]
    behavior = waiting_for(marker, *events) + printing(claude_delta("text", "ng")) + "\n" + printing(CLAUDE_SUCCESS)
    route = _stream_route(tmp_path, monkeypatch, behavior)
    deltas: list[dict] = []
    tail: list[str] = []
    with (
        httpx.Client(trust_env=False, timeout=30) as client,
        client.stream(
            "POST",
            f"{route['url']}/chat/completions",
            json={**REQUEST, "stream": True},
            headers={"Authorization": f"Bearer {route['token']}"},
        ) as answer,
    ):
        assert answer.status_code == 200
        assert answer.headers["content-type"] == "text/event-stream"
        for line in answer.iter_lines():
            if not line.startswith("data: "):
                continue
            data = line.removeprefix("data: ")
            if data == "[DONE]":
                tail.append(data)
                continue
            chunk = json.loads(data)
            deltas.append(chunk["choices"][0]["delta"])
            if chunk.get("usage"):
                tail.append("usage")
            # The fake CLI waits for this marker, so both pieces arrived while it ran.
            if len(deltas) == 2:
                marker.write_text("1")
    assert deltas[0] == {"reasoning_content": "Planning"}
    assert deltas[1] == {"content": "po"}
    content = [delta["content"] for delta in deltas if delta.get("content")]
    assert len(content) >= 2
    assert "".join(content) == "pong"
    assert tail == ["usage", "[DONE]"]


def test_codex_route_streams_commentary_and_raw_reasoning_as_thinking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Send Codex commentary and raw reasoning as ``reasoning_content``; only the final message is the answer."""
    notes = [
        {"method": "item/reasoning/textDelta", "params": {"itemId": "rs_1", "contentIndex": 0, "delta": "Think"}},
        {"method": "item/started", "params": {"item": {"id": "c1", "type": "agentMessage", "phase": "commentary"}}},
        {"method": "item/agentMessage/delta", "params": {"itemId": "c1", "delta": "Checking"}},
        {"method": "item/completed", "params": {"item": {"id": "c1", "type": "agentMessage", "text": "Checking"}}},
    ]
    fake_app_server(tmp_path, emitting(*notes, *CODEX_TURN))
    monkeypatch.setattr(config, "settings", local_settings(tmp_path))
    monkeypatch.setattr(cli_dispatch, "_gateway", None)
    model = "openai/gpt-5.6-luna"
    route = local_subscription_route(model, "codex", "agent")
    with httpx.Client(trust_env=False, timeout=30) as client:
        answer = client.post(
            f"{route['url']}/chat/completions",
            json={**REQUEST, "model": model, "stream": True},
            headers={"Authorization": f"Bearer {route['token']}"},
        )
    assert answer.status_code == 200
    events = [line.removeprefix("data: ") for line in answer.text.split("\n\n") if line]
    deltas = [json.loads(data)["choices"][0]["delta"] for data in events if data != "[DONE]"]
    thinking = "".join(delta.get("reasoning_content") or "" for delta in deltas)
    content = "".join(delta.get("content") or "" for delta in deltas)
    assert thinking == "Think\n\nChecking"
    assert content == "pong"


def test_codex_route_does_not_repeat_commentary_as_the_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Show commentary once, as thinking, when a Codex turn has no final message."""
    notes = [
        CODEX_TURN[0],
        {"method": "item/started", "params": {"item": {"id": "c1", "type": "agentMessage", "phase": "commentary"}}},
        {"method": "item/agentMessage/delta", "params": {"itemId": "c1", "delta": "Checking"}},
        {"method": "item/completed", "params": {"item": {"id": "c1", "type": "agentMessage", "text": "Checking"}}},
        *CODEX_TURN[5:],
    ]
    fake_app_server(tmp_path, emitting(*notes))
    monkeypatch.setattr(config, "settings", local_settings(tmp_path))
    monkeypatch.setattr(cli_dispatch, "_gateway", None)
    model = "openai/gpt-5.6-luna"
    route = local_subscription_route(model, "codex", "agent")
    with httpx.Client(trust_env=False, timeout=30) as client:
        answer = client.post(
            f"{route['url']}/chat/completions",
            json={**REQUEST, "model": model, "stream": True},
            headers={"Authorization": f"Bearer {route['token']}"},
        )
    assert answer.status_code == 200
    events = [line.removeprefix("data: ") for line in answer.text.split("\n\n") if line]
    deltas = [json.loads(data)["choices"][0]["delta"] for data in events if data != "[DONE]"]
    thinking = "".join(delta.get("reasoning_content") or "" for delta in deltas)
    content = "".join(delta.get("content") or "" for delta in deltas)
    assert thinking == "Checking"
    assert content == ""


def test_local_route_failure_after_streaming_ends_with_an_error_chunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End a stream with an error chunk, not a retry, when claude fails after it sent text."""
    behavior = printing(claude_delta("thinking", "x")) + "\nsys.stderr.write('API Error: 529 overloaded')\nsys.exit(1)"
    route = _stream_route(tmp_path, monkeypatch, behavior)
    with httpx.Client(trust_env=False, timeout=30) as client:
        answer = client.post(
            f"{route['url']}/chat/completions",
            json={**REQUEST, "stream": True},
            headers={"Authorization": f"Bearer {route['token']}"},
        )
    assert answer.status_code == 200
    events = [json.loads(line.removeprefix("data: ")) for line in answer.text.split("\n\n") if line]
    assert events[0]["choices"][0]["delta"] == {"reasoning_content": "x"}
    assert events[-1]["error"]["code"] == "subscription.cli_failed"
    assert len(calls(tmp_path, "claude")) == 1


def test_local_route_failure_before_any_text_keeps_its_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer a streamed call that fails before any text with its own status, as before."""
    route = _stream_route(tmp_path, monkeypatch, CAPPED)
    with httpx.Client(trust_env=False, timeout=30) as client:
        answer = client.post(
            f"{route['url']}/chat/completions",
            json={**REQUEST, "stream": True},
            headers={"Authorization": f"Bearer {route['token']}"},
        )
    assert answer.status_code == 429
    assert answer.json()["error"]["code"] == "subscription.rate_limited"


TOOLS = [{"type": "function", "function": {"name": "search", "parameters": {"type": "object"}}}]
TOOL_REQUEST = {**REQUEST, "tools": TOOLS}
WRITTEN_CALL = (
    'Calling it now.\n```json\n{"tool_calls": [{"name": "search", "args": {"q": "x"}}]}\n```\n\n[[ ## completed ## ]]'
)


@pytest.mark.parametrize(
    ("text", "content"),
    [
        (WRITTEN_CALL, "Calling it now.\n"),
        ('{"tool_calls": [{"name": "search", "args": {"q": "x"}}]}', None),
        (
            '{"tool_calls": [{"type": "function", "function": {"name": "search", "arguments": "{\\"q\\": \\"x\\"}"}}]}',
            None,
        ),
    ],
)
def test_written_tool_call_becomes_a_native_tool_call(tmp_path: Path, text: str, content: str | None) -> None:
    """Answer a tool call the CLI wrote as JSON text with native ``tool_calls``, keeping the text before it."""
    fake_cli(tmp_path, "claude", printing({**CLAUDE_SUCCESS, "result": text}))
    result = CliDispatcher(None, "claude", MODEL, "agent", local_settings(tmp_path)).dispatch(
        "/chat/completions", TOOL_REQUEST
    )
    [choice] = _body(result)["choices"]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] == content
    [call] = choice["message"]["tool_calls"]
    assert call["type"] == "function"
    assert call["id"].startswith("call_")
    assert call["function"]["name"] == "search"
    assert json.loads(call["function"]["arguments"]) == {"q": "x"}


@pytest.mark.parametrize(
    ("request_body", "text"),
    [
        (TOOL_REQUEST, "The answer is 4."),
        (TOOL_REQUEST, '{"tool_calls": [{"name": "delete_everything", "args": {}}]}'),
        (TOOL_REQUEST, '{"tool_calls": [{"name": "search", "args": "not json"}]}'),
        (TOOL_REQUEST, '{"tool_calls": []}'),
        (REQUEST, '{"tool_calls": [{"name": "search", "args": {}}]}'),
    ],
)
def test_text_that_is_not_a_declared_tool_call_stays_text(tmp_path: Path, request_body: dict, text: str) -> None:
    """Keep plain text, undeclared tools, bad arguments and tool-less requests as text."""
    fake_cli(tmp_path, "claude", printing({**CLAUDE_SUCCESS, "result": text}))
    result = CliDispatcher(None, "claude", MODEL, "agent", local_settings(tmp_path)).dispatch(
        "/chat/completions", request_body
    )
    [choice] = _body(result)["choices"]
    assert choice["finish_reason"] == "stop"
    assert choice["message"] == {"role": "assistant", "content": text}


def _sse(text: str) -> list[dict]:
    """Return the JSON chunks of an SSE answer, checking it ends with ``[DONE]``.

    Args:
        text: The SSE body.

    Returns:
        The chunks, in order.
    """
    events = [line.removeprefix("data: ") for line in text.split("\n\n") if line]
    assert events[-1] == "[DONE]"
    return [json.loads(event) for event in events[:-1]]


def test_stream_written_tool_call_becomes_a_native_tool_call(tmp_path: Path) -> None:
    """Send a written tool call in a buffered stream as ``tool_calls`` with finish reason ``tool_calls``."""
    fake_cli(tmp_path, "claude", printing({**CLAUDE_SUCCESS, "result": WRITTEN_CALL}))
    dispatcher = CliDispatcher(None, "claude", MODEL, "agent", local_settings(tmp_path))
    chunks = _sse(dispatcher.dispatch("/chat/completions", {**TOOL_REQUEST, "stream": True}).body.decode())
    [call] = chunks[0]["choices"][0]["delta"]["tool_calls"]
    assert call["index"] == 0
    assert call["function"]["name"] == "search"
    assert chunks[0]["choices"][0]["delta"]["content"] == "Calling it now.\n"
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"


def _live_stream(
    route: dict[str, str], marker: Path | None = None, after: str = "", request: dict = TOOL_REQUEST
) -> list[dict]:
    """Read a streamed request (a tools request by default) from the loopback route, chunk by chunk.

    Args:
        route: The route.
        marker: A file to write once the content so far equals ``after``; the
            fake CLI waits for it, so that content arrived while it ran.
        after: The content that releases the fake CLI.
        request: The chat completion body to stream.

    Returns:
        The JSON chunks, in order.
    """
    chunks: list[dict] = []
    content = ""
    with (
        httpx.Client(trust_env=False, timeout=30) as client,
        client.stream(
            "POST",
            f"{route['url']}/chat/completions",
            json={**request, "stream": True},
            headers={"Authorization": f"Bearer {route['token']}"},
        ) as answer,
    ):
        assert answer.status_code == 200
        for line in answer.iter_lines():
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            chunks.append(json.loads(line.removeprefix("data: ")))
            content += chunks[-1]["choices"][0]["delta"].get("content") or ""
            if marker is not None and content == after:
                marker.write_text("1")
    return chunks


def _contents(chunks: list[dict]) -> list[str]:
    """Return the non-empty content deltas of a stream."""
    return [chunk["choices"][0]["delta"]["content"] for chunk in chunks if chunk["choices"][0]["delta"].get("content")]


def _texts(text: str, size: int) -> list[dict]:
    """Return claude text-delta events that write ``text`` in pieces of ``size`` characters."""
    return [claude_delta("text", text[i : i + size]) for i in range(0, len(text), size)]


def test_local_route_with_tools_streams_a_plain_answer_while_the_cli_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Send a tools request's plain answer in more than one delta before claude exits."""
    marker = tmp_path / "seen"
    events = [claude_delta("thinking", "Planning"), claude_delta("text", "po")]
    behavior = waiting_for(marker, *events) + printing(claude_delta("text", "ng")) + "\n" + printing(CLAUDE_SUCCESS)
    chunks = _live_stream(_stream_route(tmp_path, monkeypatch, behavior), marker, "po")
    assert chunks[0]["choices"][0]["delta"] == {"reasoning_content": "Planning"}
    assert _contents(chunks)[:2] == ["po", "ng"]
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


@pytest.mark.parametrize("size", [1, 3])
@pytest.mark.parametrize(
    "block",
    [
        '```json\n{"tool_calls": [{"name": "search", "args": {"q": "x"}}]}\n```\n\n[[ ## completed ## ]]',
        '{ "tool_calls": [{"name": "search", "args": {"q": "x"}}]}',
    ],
)
def test_local_route_streams_prose_but_never_a_written_tool_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, block: str, size: int
) -> None:
    """Stream the prose live, hold the tool-call block, and end with native ``tool_calls``."""
    marker = tmp_path / "seen"
    prose = "Calling it now.\n"
    text = prose + block
    behavior = waiting_for(marker, claude_delta("thinking", "Planning"), *_texts(prose, size))
    behavior += "\n".join(printing(event) for event in [*_texts(block, size), {**CLAUDE_SUCCESS, "result": text}])
    chunks = _live_stream(_stream_route(tmp_path, monkeypatch, behavior), marker, prose)
    contents = _contents(chunks)
    assert "".join(contents) == prose
    assert not any(mark in piece for piece in contents for mark in ("`", "{", "tool_calls"))
    [call] = next(
        chunk["choices"][0]["delta"]["tool_calls"] for chunk in chunks if "tool_calls" in chunk["choices"][0]["delta"]
    )
    assert call["function"]["name"] == "search"
    assert json.loads(call["function"]["arguments"]) == {"q": "x"}
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert len({chunk["id"] for chunk in chunks}) == 1


def test_local_route_without_tools_streams_a_written_tool_call_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stream DSPy's text-protocol tool call while claude runs when the request declares no tools."""
    marker = tmp_path / "seen"
    head = '[[ ## tool_calls ## ]]\n{"tool_calls": [{"name": "search"'
    tail = ', "args": {"q": "x"}}]}\n\n[[ ## completed ## ]]'
    behavior = waiting_for(marker, *_texts(head, 4))
    behavior += "\n".join(printing(event) for event in [*_texts(tail, 4), {**CLAUDE_SUCCESS, "result": head + tail}])
    chunks = _live_stream(_stream_route(tmp_path, monkeypatch, behavior), marker, head, request=REQUEST)
    assert "".join(_contents(chunks)) == head + tail
    assert not any("tool_calls" in chunk["choices"][0]["delta"] for chunk in chunks)
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


@pytest.mark.parametrize(
    "text",
    [
        'Use {x} or {"answer": 1}, then `code` and ```python\nx = {1: 2}\n``` done.',
        '{"tool_calls": [{"name": "delete_everything", "args": {}}]}',
        'Try {"tool_calls": [{"name": "search", "args": "not json"}]} later.',
    ],
)
def test_local_route_sends_held_text_that_is_no_tool_call_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """Send braces, fences and invalid tool calls as content exactly once, finishing with ``stop``."""
    events = [*_texts(text, 1), {**CLAUDE_SUCCESS, "result": text}]
    chunks = _live_stream(_stream_route(tmp_path, monkeypatch, "\n".join(printing(event) for event in events)))
    assert "".join(_contents(chunks)) == text
    assert not any("tool_calls" in chunk["choices"][0]["delta"] for chunk in chunks)
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Engine]:
    """A private wallet with 100 cents for the run's budget."""
    engine = create_engine(f"sqlite:///{tmp_path / 'dispatch.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=100, grant_remaining=0)
        )
        session.commit()
    yield engine
    engine.dispose()


def _run_runtime(database: Engine, total: int) -> BudgetRuntime:
    """Create a run-phase authority over a real capped budget.

    Args:
        database: The test database.
        total: The budget limit in cents.

    Returns:
        The runtime.
    """
    service = BudgetService(engine=database)
    budget = service.create("alice", total, idempotency_key="run")
    service.attach_to_job(budget.id, "alice", "job-1", expected_revision=budget.revision)
    return BudgetRuntime(service, username="alice", budget_id=budget.id, generation=0, phase="run", wait_timeout=0)


def test_subscription_call_moves_the_budget_and_leaves_the_wallet_alone(database: Engine, tmp_path: Path) -> None:
    """A served call settles its list price against the limit; the subscription pays, so the wallet keeps its funds."""
    runtime = _run_runtime(database, 50)
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))

    result = CliDispatcher(runtime, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )

    assert result.status == 200
    cost = Decimal(str(_body(result)["usage"]["cost"]))
    budget = runtime.service.get(runtime.budget_id, "alice")
    assert budget.run_spent_cents > 0
    assert budget.run_spent_cents == ChargePolicy("subscription_model").convert(cost).total
    assert (budget.wallet_run_spent_cents, budget.wallet_reserved_cents, budget.billed_cents) == (0, 0, 0)
    with Session(database) as session:
        wallet = session.get(BillingCustomerModel, "alice")
    assert wallet is not None
    assert wallet.balance_cents == 100


def test_run_goes_at_most_one_call_past_its_limit(
    database: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The call that crosses the limit runs and stops the run; the next call never starts its CLI."""
    # Each call costs about 15.6 cents at these prices (its writes are 1-hour writes at 2x input), so the
    # third call crosses a 40-cent limit.
    monkeypatch.setattr(cli_dispatch, "_list_prices", lambda model: TokenPrices(prompt=3e-5, completion=1e-4))
    runtime = _run_runtime(database, 40)
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    dispatcher = CliDispatcher(runtime, "claude", MODEL, "judge", local_settings(tmp_path))

    for _ in range(3):
        assert dispatcher.dispatch("/chat/completions", REQUEST).status == 200
    assert runtime.stop.stopped
    with pytest.raises(BudgetReached):
        dispatcher.dispatch("/chat/completions", REQUEST)

    assert len(calls(tmp_path, "claude")) == 3
    budget = runtime.service.get(runtime.budget_id, "alice")
    assert budget.run_spent_cents <= 40
    assert budget.blocked_reason == "budget_reached"


def test_the_meter_reads_the_run_price_snapshot_and_no_lookup(
    database: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run's calls price at the list prices that submit stored, so the meter needs no lookup during the run."""
    settings = local_settings(tmp_path)
    runtime = _run_runtime(database, 50)
    save_run_prices(settings.local_state_dir, str(runtime.budget_id), {MODEL: PRICES})

    def no_lookup(model: str) -> TokenPrices:
        """Fail: a run with a snapshot must not look a price up."""
        raise AssertionError(f"looked up {model}")

    monkeypatch.setattr(cli_dispatch, "_list_prices", no_lookup)
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))

    result = CliDispatcher(runtime, "claude", MODEL, "judge", settings).dispatch("/chat/completions", REQUEST)

    # The fixture's writes are 1-hour writes, which Anthropic bills at twice the input rate.
    expected = 2 * 1e-6 + 2275 * 2e-6 + 649 * 1e-7 + 4 * 5e-6
    assert _body(result)["usage"]["cost"] == pytest.approx(expected)
    budget = runtime.service.get(runtime.budget_id, "alice")
    assert budget.run_spent_cents == ChargePolicy("subscription_model").convert(Decimal(str(expected))).total


def test_a_missing_snapshot_is_not_cached_and_the_cache_is_bounded(
    database: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run read before its snapshot exists sees it once saved, and old runs leave the cache."""
    settings = local_settings(tmp_path)
    runtime = _run_runtime(database, 50)
    monkeypatch.setattr(cli_dispatch, "_run_prices", OrderedDict())
    monkeypatch.setattr(cli_dispatch, "_list_prices", lambda model: None)

    assert cli_dispatch.model_list_prices(runtime, settings, MODEL) is None
    save_run_prices(settings.local_state_dir, str(runtime.budget_id), {MODEL: PRICES})
    assert cli_dispatch.model_list_prices(runtime, settings, MODEL) == PRICES

    for index in range(cli_dispatch._RUN_PRICES_LIMIT + 5):
        cli_dispatch._run_prices[f"old-{index}"] = {MODEL: PRICES}
    service = BudgetService(engine=database)
    budget = service.create("alice", 50, idempotency_key="newest")
    newest = BudgetRuntime(service, username="alice", budget_id=budget.id, generation=0, phase="setup")
    save_run_prices(settings.local_state_dir, str(newest.budget_id), {MODEL: PRICES})
    assert cli_dispatch.model_list_prices(newest, settings, MODEL) == PRICES
    assert len(cli_dispatch._run_prices) == cli_dispatch._RUN_PRICES_LIMIT
    assert next(reversed(cli_dispatch._run_prices)) == str(newest.budget_id)


def test_an_overage_joins_its_call_row_and_adds_no_call(
    database: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call above its estimate settles the rest as an overage, which the Usage tab shows as no extra call."""
    # The cache write dwarfs the estimate (prompt plus a typical answer), so the call settles an overage.
    monkeypatch.setattr(
        cli_dispatch, "_list_prices", lambda model: TokenPrices(prompt=1e-6, completion=1e-9, cache_write=1e-4)
    )
    runtime = _run_runtime(database, 500)
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))

    result = CliDispatcher(runtime, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )

    assert result.status == 200
    records = load_records(database, str(runtime.budget_id))
    assert len(records) == 2
    rows = aggregate(records, proposer=False)
    assert [(row.model, row.calls) for row in rows] == [(MODEL, 1)]
    budget = runtime.service.get(runtime.budget_id, "alice")
    cost = Decimal(str(_body(result)["usage"]["cost"]))
    assert budget.run_spent_cents == ChargePolicy("subscription_model").convert(cost).total


def test_an_overage_waits_out_another_lanes_call_below_the_limit(database: Engine) -> None:
    """Another lane's in-flight call holds the room only until it settles, so the overage waits (SKY-1144).

    Before the fix, the overage recorded only the room that lane left free and stopped the run at 10 of 100 cents.
    """
    runtime = _run_runtime(database, 100)
    policy = ChargePolicy("subscription_model")
    other = BudgetRuntime(
        runtime.service, username="alice", budget_id=runtime.budget_id, generation=0, phase="run", wait_timeout=0
    )
    reserved = threading.Event()
    release = threading.Event()

    def other_call() -> PaidResult[None]:
        """Hold 80 cents in flight until the test releases the call."""
        reserved.set()
        release.wait(5)
        return PaidResult(value=None, provider_usd=Decimal("0.05"), evidence={})

    lane = threading.Thread(
        target=other.execute,
        args=(operation_quote({"lane": "b"}, Decimal("0.80"), policy, {}), policy, other_call),
        kwargs={"operation_key": "lane-b", "cost_kind": "model"},
    )
    lane.start()
    assert reserved.wait(5)
    threading.Timer(0.3, release.set).start()

    cli_dispatch.metered_call(
        runtime,
        policy,
        lambda: ("hi", Decimal("0.40"), {"model": MODEL}),
        Decimal("0.10"),
        {"lane": "a"},
        {"model": MODEL},
        operation_key="lane-a",
        role="judge",
    )
    lane.join(5)

    assert not runtime.stop.stopped
    assert runtime.service.get(runtime.budget_id, "alice").run_spent_cents == 45


def test_another_lanes_reservation_does_not_stop_a_call_below_the_limit(database: Engine) -> None:
    """A call waits out another lane's in-flight call and then runs in the settled room (SKY-1144).

    90 of 100 cents are settled and another lane holds 10 in flight. Before the fix, the room left out that
    hold, so the call reserved its whole 20-cent estimate, the ledger refused it, and the run stopped at 90.
    """
    runtime = _run_runtime(database, 100)
    policy = ChargePolicy("subscription_model")
    runtime.execute(
        operation_quote({"call": "first"}, Decimal("0.90"), policy, {}),
        policy,
        lambda: PaidResult(value=None, provider_usd=Decimal("0.90"), evidence={}),
        operation_key="first",
        cost_kind="model",
    )
    other = BudgetRuntime(
        runtime.service, username="alice", budget_id=runtime.budget_id, generation=0, phase="run", wait_timeout=0
    )
    reserved = threading.Event()
    release = threading.Event()

    def other_call() -> PaidResult[None]:
        """Hold 10 cents in flight until the test releases the call, then settle 5."""
        reserved.set()
        release.wait(5)
        return PaidResult(value=None, provider_usd=Decimal("0.05"), evidence={})

    lane = threading.Thread(
        target=other.execute,
        args=(operation_quote({"lane": "b"}, Decimal("0.10"), policy, {}), policy, other_call),
        kwargs={"operation_key": "lane-b", "cost_kind": "model"},
    )
    lane.start()
    assert reserved.wait(5)
    threading.Timer(0.3, release.set).start()
    waiting = BudgetRuntime(
        runtime.service, username="alice", budget_id=runtime.budget_id, generation=0, phase="run", wait_timeout=5
    )

    value = cli_dispatch.metered_call(
        waiting,
        policy,
        lambda: ("hi", Decimal("0.03"), {"model": MODEL}),
        Decimal("0.20"),
        {"lane": "a"},
        {"model": MODEL},
        operation_key="lane-a",
        role="judge",
    )
    lane.join(5)

    assert value == "hi"
    assert not waiting.stop.stopped
    budget = runtime.service.get(runtime.budget_id, "alice")
    assert budget.run_spent_cents == 98
    assert budget.blocked_reason is None


def test_one_hour_cache_writes_cost_the_one_hour_rate() -> None:
    """1-hour writes cost twice the input rate at Anthropic, and 5-minute writes the listed write rate (SKY-1144).

    Before the fix, both kinds cost the listed 5-minute rate.
    """
    usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 10,
        "cache_read_tokens": 100,
        "cache_write_5m_tokens": 200,
        "cache_write_1h_tokens": 300,
    }

    cost = cli_dispatch.usage_list_usd(MODEL, usage, PRICES)

    expected = 400 * 1e-6 + 100 * 1e-7 + 200 * 1.25e-6 + 300 * 2e-6 + 10 * 5e-6
    assert float(cost) == pytest.approx(expected)


def test_capped_budget_refuses_a_call_it_cannot_price(
    database: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capped budget never meters a call at zero, so an unpriced model gets 422 and no CLI runs (SKY-1144).

    Repo-judge sessions and setup checks make capped budgets with no price snapshot. Before the fix, their
    calls settled at zero and the limit never stopped them.
    """
    monkeypatch.setattr(cli_dispatch, "_list_prices", lambda model: None)
    runtime = _run_runtime(database, 50)
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))

    result = CliDispatcher(runtime, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )

    assert result.status == 422
    assert _body(result)["error"]["code"] == "budget.model_price_unknown"
    assert _body(result)["error"]["model"] == MODEL
    assert calls(tmp_path, "claude") == []
    assert runtime.service.get(runtime.budget_id, "alice").run_spent_cents == 0


def test_uncapped_budget_runs_a_call_it_cannot_price(
    database: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no limit there is nothing to stop at, so an unpriced model still runs."""
    monkeypatch.setattr(cli_dispatch, "_list_prices", lambda model: None)
    service = BudgetService(engine=database)
    budget = service.create("alice", 50, idempotency_key="uncapped", uncapped=True)
    service.attach_to_job(budget.id, "alice", "job-1", expected_revision=budget.revision)
    runtime = BudgetRuntime(service, username="alice", budget_id=budget.id, generation=0, phase="run", wait_timeout=0)
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))

    result = CliDispatcher(runtime, "claude", MODEL, "judge", local_settings(tmp_path)).dispatch(
        "/chat/completions", REQUEST
    )

    assert result.status == 200
    assert len(calls(tmp_path, "claude")) == 1


def test_a_call_above_the_room_runs_when_the_runtime_keeps_cents(database: Engine) -> None:
    """The room leaves out the runtime's kept cents, so a call above it runs and settles an overage (SKY-1144).

    Before the fix, the call reserved the room with the kept cents in it, and the ledger refused the call.
    """
    service = BudgetService(engine=database)
    budget = service.create("alice", 100, idempotency_key="setup", setup_in_total=True)
    runtime = BudgetRuntime(
        service, username="alice", budget_id=budget.id, generation=0, phase="setup", wait_timeout=0, keep_cents=30
    )
    ran: list[bool] = []

    def run() -> tuple[str, Decimal, dict[str, Any]]:
        """Run the call at 80 cents of list price."""
        ran.append(True)
        return "hi", Decimal("0.80"), {"model": MODEL}

    value = cli_dispatch.metered_call(
        runtime,
        ChargePolicy("subscription_model"),
        run,
        Decimal("0.90"),
        {"call": "a"},
        {"model": MODEL},
        operation_key="setup-call",
        role="judge",
    )

    assert value == "hi"
    assert ran == [True]
    assert service.get(budget.id, "alice").limit_spent_cents == 70


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_a_used_reset_lets_the_dispatcher_run_the_capped_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli: CliProvider
) -> None:
    """The limit card's Reset ends the saved cap, so its retried turn runs on that CLI (SKY-1190).

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
        cli: The CLI under test.
    """
    settings = config.Settings(local_state_dir=str(tmp_path))
    write_cli_limit(settings, cli, datetime(2030, 1, 1, tzinfo=UTC), "capped")
    assert cli_dispatch._future_reset(settings, cli) is not None
    monkeypatch.setattr(cli_quota, "use_claude_reset", lambda: "reset")
    monkeypatch.setattr(cli_quota, "use_codex_reset", lambda _settings: "reset")
    assert cli_quota.use_cli_reset(cli, settings) == "reset"
    assert cli_dispatch._future_reset(settings, cli) is None
