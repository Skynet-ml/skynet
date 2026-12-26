"""Tests for ``MeteredLM`` usage aggregation and its history-free contract.

``MeteredLM`` replaces dspy's per-call history retention (full prompts and
responses, three lists deep) with running usage totals. These tests pin the
two properties the swap relies on: nothing is retained anywhere, and the
billing/telemetry readers see exactly the numbers the old history walk
produced — including the fallback path for plain/mocked LMs.
"""

import json
import threading
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import anyio
import anyio.to_thread
import dspy
import litellm
import pytest
from dspy.clients.base_lm import GLOBAL_HISTORY
from dspy.streaming import StreamListener, StreamResponse
from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

from core.billing.model_gateway import ROUTE_KEY
from core.models import ModelConfig
from core.service_gateway import language_models
from core.service_gateway.language_models import (
    LmUsageTotals,
    MeteredLM,
    activate_job_lm_budget,
    activate_job_usage_registry,
    build_language_model,
    job_usage_snapshot,
    model_usages_from_history,
    total_tokens_from_history,
    usage_by_model_from_history,
)


def _entry(prompt: int | None = None, completion: int | None = None, total: int | None = None) -> dict:
    """Build a minimal history entry with the given usage numbers.

    Args:
        prompt: ``prompt_tokens`` value, omitted when ``None``.
        completion: ``completion_tokens`` value, omitted when ``None``.
        total: ``total_tokens`` value, omitted when ``None``.

    Returns:
        A dict shaped like the entries ``dspy.LM`` hands to ``update_history``.
    """
    usage: dict = {}
    if prompt is not None:
        usage["prompt_tokens"] = prompt
    if completion is not None:
        usage["completion_tokens"] = completion
    if total is not None:
        usage["total_tokens"] = total
    return {"prompt": "q", "response": "r", "usage": usage}


def _metered() -> MeteredLM:
    """Construct a MeteredLM without any network access."""
    return MeteredLM(model="openai/gpt-4o-mini", cache=False)


def test_update_history_aggregates_and_retains_nothing():
    """Usage folds into totals; per-LM and global history stay empty."""
    lm = _metered()
    global_before = len(GLOBAL_HISTORY)

    lm.update_history(_entry(prompt=100, completion=40))
    lm.update_history(_entry(total=60))
    lm.update_history({"prompt": "q", "response": "r", "usage": {}})

    assert lm.history == []
    assert len(GLOBAL_HISTORY) == global_before
    totals = lm.usage_totals
    assert totals.calls == 3
    assert totals.total_tokens == 140 + 60
    assert totals.input_tokens == 100 + 60  # total-only entries attribute to input
    assert totals.output_tokens == 40
    assert totals.total_found
    assert totals.split_found


def test_no_usage_reads_as_untracked():
    """Calls without usage leave token readers at None."""
    lm = _metered()
    lm.update_history({"prompt": "q", "response": "r", "usage": {}})

    assert total_tokens_from_history(lm) is None
    assert usage_by_model_from_history(lm) is None


def test_readers_prefer_metered_totals():
    """The aggregate feeds both token readers."""
    lm = _metered()
    lm.update_history(_entry(prompt=10, completion=5))
    lm.update_history(_entry(prompt=20, completion=15))

    assert total_tokens_from_history(lm) == 50
    assert usage_by_model_from_history(lm) == {lm.model: (30, 20)}


def test_history_fallback_matches_old_semantics():
    """Plain/mocked LMs with a history list still total the old way."""
    stub = SimpleNamespace(model="mock/model", history=[_entry(prompt=7, completion=3), _entry(total=10)])

    assert total_tokens_from_history(stub) == 20
    assert usage_by_model_from_history(stub) == {"mock/model": (17, 3)}


def test_mixed_metered_and_history_lms_sum():
    """One metered and one history-backed LM combine in a single read."""
    lm = _metered()
    lm.update_history(_entry(prompt=100, completion=50))
    stub = SimpleNamespace(model="mock/model", history=[_entry(prompt=1, completion=2)])

    assert total_tokens_from_history(lm, stub, None) == 153
    assert usage_by_model_from_history(lm, stub) == {lm.model: (100, 50), "mock/model": (1, 2)}


def test_copy_shares_usage_totals():
    """Calls made through dspy's internal ``copy()`` clones are still counted."""
    lm = _metered()
    clone = lm.copy()
    clone.update_history(_entry(prompt=5, completion=5))

    assert isinstance(clone.usage_totals, LmUsageTotals)
    assert lm.usage_totals.calls == 1
    assert total_tokens_from_history(lm) == 10


def test_job_lm_budget_serializes_concurrent_forward_calls(monkeypatch):
    """With a budget of 1, a second ``forward`` waits for the first's permit."""
    state = {"active": 0, "max": 0}
    lock = threading.Lock()
    release = threading.Event()

    def fake_forward(self, *args, **kwargs):
        """Track overlapping entries while holding until released."""
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        release.wait(timeout=5)
        with lock:
            state["active"] -= 1
        return "ok"

    monkeypatch.setattr(dspy.LM, "forward", fake_forward)
    activate_job_lm_budget(1)
    try:
        lm = _metered()
        threads = [threading.Thread(target=lm.forward) for _ in range(2)]
        for t in threads:
            t.start()
        # Let the second thread reach the gate; it must block outside
        # fake_forward while the first holds the single permit.
        time.sleep(0.05)
        with lock:
            assert state["active"] == 1
        release.set()
        for t in threads:
            t.join(timeout=5)
        assert state["max"] == 1
    finally:
        activate_job_lm_budget(0)


def test_job_lm_budget_zero_disables_the_gate(monkeypatch):
    """A non-positive budget removes the gate entirely; calls overlap freely."""
    state = {"active": 0, "max": 0}
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=5)

    def fake_forward(self, *args, **kwargs):
        """Rendezvous both calls inside the LM to prove they overlap."""
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        barrier.wait()
        with lock:
            state["active"] -= 1
        return "ok"

    monkeypatch.setattr(dspy.LM, "forward", fake_forward)
    activate_job_lm_budget(0)
    lm = _metered()
    threads = [threading.Thread(target=lm.forward) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert state["max"] == 2


def test_reported_cost_covers_its_tokens():
    """A call with ``usage.cost`` bills that cost; BYOK adds the upstream inference cost."""
    lm = _metered()
    lm.update_history({"usage": {"prompt_tokens": 100, "completion_tokens": 50, "cost": 0.002}})
    lm.update_history(
        {
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "cost": 0.0001,
                "is_byok": True,
                "cost_details": {"upstream_inference_cost": 0.001},
            }
        }
    )
    lm.update_history({"usage": {"prompt_tokens": 7, "completion_tokens": 3}})

    [row] = model_usages_from_history(lm)
    assert row.model == "openai/gpt-4o-mini"
    assert row.input_tokens == 117
    assert row.output_tokens == 58
    assert abs(row.reported_cost_usd - 0.0031) < 1e-12
    assert row.reported_input_tokens == 110
    assert row.reported_output_tokens == 55


def test_unreported_calls_keep_cache_and_reasoning_counts():
    """Without a reported cost, cache and reasoning tokens are kept for their own rates."""
    lm = _metered()
    lm.update_history(
        {
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "prompt_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 100},
                "completion_tokens_details": {"reasoning_tokens": 150},
            }
        }
    )
    lm.update_history({"usage": {"prompt_tokens": 50, "completion_tokens": 10, "cache_read_input_tokens": 20}})

    [row] = model_usages_from_history(lm)
    assert row.reported_cost_usd == 0
    assert row.cache_read_tokens == 620
    assert row.cache_write_tokens == 100
    assert row.reasoning_tokens == 150


def test_job_usage_snapshot_reports_every_lm_built_after_activation(monkeypatch: pytest.MonkeyPatch):
    """A job child's snapshot sums all tracked LMs in result-row shape, so a failed run can be billed."""
    monkeypatch.setattr(language_models, "_job_lm_registry", None)
    untracked = _metered()
    untracked.update_history(_entry(prompt=999, completion=999))
    assert job_usage_snapshot() == []

    activate_job_usage_registry()
    first, second = _metered(), _metered()
    first.update_history(_entry(prompt=100, completion=40))
    second.update_history(_entry(prompt=10, completion=5))

    (row,) = job_usage_snapshot()
    assert row["model"] == "openai/gpt-4o-mini"
    assert (row["input_tokens"], row["output_tokens"]) == (110, 45)


def test_job_usage_snapshot_never_raises(monkeypatch: pytest.MonkeyPatch):
    """A snapshot failure yields no rows instead of breaking the progress event it rides on."""
    monkeypatch.setattr(language_models, "_job_lm_registry", [object()])

    def boom(*_lms):
        """Fail like a broken model history read.

        Args:
            *_lms: The tracked models, ignored.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("bad history")

    monkeypatch.setattr(language_models, "model_usages_from_history", boom)
    assert job_usage_snapshot() == []


def _stream(monkeypatch: pytest.MonkeyPatch, deltas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Let LiteLLM stream fixed deltas for each call.

    Args:
        monkeypatch: Replaces LiteLLM's call.
        deltas: The delta of each chunk.

    Returns:
        The list that receives each request.
    """
    requests: list[dict[str, Any]] = []

    async def acompletion(**request: Any) -> AsyncIterator[ModelResponseStream]:
        """Answer one call.

        Args:
            **request: The provider request.

        Returns:
            The stream.
        """
        requests.append(request)

        async def chunks() -> AsyncIterator[ModelResponseStream]:
            """Yield the chunks, and one that ends the reply."""
            for delta in deltas:
                yield ModelResponseStream(id="r", model="m", choices=[StreamingChoices(index=0, delta=Delta(**delta))])
            yield ModelResponseStream(
                id="r", model="m", choices=[StreamingChoices(index=0, delta=Delta(), finish_reason="stop")]
            )

        return chunks()

    monkeypatch.setattr(litellm, "acompletion", acompletion)
    return requests


async def _relayed(lm: dspy.LM, **kwargs: Any) -> tuple[list[dict[str, Any]], list[Any]]:
    """Make one streamed call and read its chunks as the chat does.

    Args:
        lm: The LM.
        **kwargs: The call's arguments.

    Returns:
        The delta of each chunk, and the call's outputs.
    """
    send, receive = anyio.create_memory_object_stream[Any](100)

    def call() -> list[Any]:
        """Run the call with its chunks sent to the stream."""
        with dspy.context(send_stream=send):
            return lm(**kwargs)

    outputs = await anyio.to_thread.run_sync(call)
    send.close()
    return [chunk.model_dump()["choices"][0]["delta"] async for chunk in receive], outputs


def _call_delta(arguments: str, index: int = 0) -> dict[str, Any]:
    """Build a delta that holds a part of a tool call.

    Args:
        arguments: The part of the arguments.
        index: The call's place in the reply.

    Returns:
        The delta.
    """
    function = {"name": "submit", "arguments": arguments}
    return {"tool_calls": [{"index": index, "id": f"c{index}", "type": "function", "function": function}]}


_PARTS = {
    "split": (["ok \ud83d", "\ude00 end"], "ok 😀 end"),
    "split-at-each-place": (["\ud83d", "\ude00", "\ud83d", "\ude00"], "😀😀"),
    "alone": (["half \ud83d x", "y \ude00"], "half ? xy ?"),
    "alone-at-a-cut": (["half \ud83d", " x"], "half ? x"),
    "two-highs": (["a \ud83d", "\ud83d\ude00"], "a ?😀"),
    "whole": (["שלום 😀", " end"], "שלום 😀 end"),
}
_FIELDS = {
    "content": (lambda text: {"content": text}, lambda delta: delta["content"]),
    "reasoning": (lambda text: {"reasoning_content": text}, lambda delta: delta["reasoning_content"]),
    "details": (
        lambda text: {"reasoning_details": [{"type": "reasoning.text", "text": text}]},
        lambda delta: delta["reasoning_details"][0]["text"],
    ),
    "arguments": (
        _call_delta,
        lambda delta: delta["tool_calls"][0]["function"]["arguments"],
    ),
}


@pytest.mark.parametrize("parts", _PARTS)
@pytest.mark.parametrize("field", _FIELDS)
async def test_a_character_in_two_chunks_arrives_whole(monkeypatch: pytest.MonkeyPatch, field: str, parts: str) -> None:
    """A provider can cut an emoji between two chunks; the stream and the reply hold it whole, and no half (SM-i-1)."""
    sent, expected = _PARTS[parts]
    write, read = _FIELDS[field]
    _stream(monkeypatch, [write(text) for text in sent])
    deltas, [output] = await _relayed(_metered(), messages=[{"role": "user", "content": "go"}])
    texts = [read(delta) or "" for delta in deltas[: len(sent)]]
    for text in texts:
        text.encode()
    assert "".join(texts) == expected
    reply = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False, default=str)
    if field != "details":
        assert expected in reply


async def test_the_halves_of_two_tool_calls_do_not_mix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each tool call keeps its own cut character, although their parts arrive in turn."""
    parts = [("a\ud83d", 0), ("b\ud83d", 1), ("\ude00", 0), ("\ude01", 1)]
    _stream(monkeypatch, [_call_delta(text, index) for text, index in parts])
    deltas, _ = await _relayed(_metered(), messages=[{"role": "user", "content": "go"}])
    calls = [call for delta in deltas for call in delta.get("tool_calls") or []]
    texts = ["".join(call["function"]["arguments"] for call in calls if call["index"] == index) for index in (0, 1)]
    assert texts == ["a😀", "b😁"]


@pytest.mark.parametrize("streamed", [True, False])
async def test_a_request_holds_no_half_character(monkeypatch: pytest.MonkeyPatch, streamed: bool) -> None:
    """The provider's client refuses a request with half a character, so it goes out as ``?``; the rest is as sent."""
    requests = _stream(monkeypatch, [{"content": "ok"}])

    def completion(**request: Any) -> litellm.ModelResponse:
        """Answer a call that does not stream.

        Args:
            **request: The provider request.

        Returns:
            A reply.
        """
        requests.append(request)
        return litellm.ModelResponse(choices=[{"message": {"role": "assistant", "content": "ok"}}])

    monkeypatch.setattr(litellm, "completion", completion)
    call = {"id": "c", "type": "function", "function": {"name": "f", "arguments": '{"q": "\ud83d"}'}}
    messages = [
        {"role": "assistant", "content": None, "reasoning_content": "\ud83d", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c", "content": "שלום 😀 \x00 \ud83d\ude00 \ud83d"},
    ]
    lm = _metered()
    if streamed:
        await _relayed(lm, messages=messages)
    else:
        lm(messages=messages)
    [request] = requests
    [asked, answered] = request["messages"]
    assert asked["reasoning_content"] == "?"
    assert asked["tool_calls"][0]["function"]["arguments"] == '{"q": "?"}'
    assert answered["content"] == "שלום 😀 \x00 😀 ?"
    assert messages[0]["reasoning_content"] == "\ud83d"


def test_a_workflow_preview_streams_a_cut_character_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """The preview reads the same stream through a DSPy listener."""
    text = "[[ ## answer ## ]]\nok \ud83d|\ude00 end of the answer|\n\n[[ ## completed ## ]]"
    _stream(monkeypatch, [{"content": part} for part in text.split("|")])
    listener = StreamListener(signature_field_name="answer")
    predict = dspy.Predict("question -> answer")
    program = cast(Any, dspy.streamify(predict, stream_listeners=[listener], async_streaming=False))
    with dspy.context(lm=_metered()):
        items = list(program(question="q"))
    assert "".join(item.chunk for item in items if isinstance(item, StreamResponse)) == "ok 😀 end of the answer"
    assert items[-1].answer == "ok 😀 end of the answer"


@pytest.mark.parametrize("model", ["litellm_proxy/x/y", "openrouter/x/y"])
async def test_streamed_call_asks_the_host_for_its_usage(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    """A streamed call records the host's tokens, not LiteLLM's own count, which leaves out the tools (SKY-1459)."""
    requests = _stream(monkeypatch, [{"content": "hi"}])
    lm = MeteredLM(model=model, api_key="test", cache=False)

    await _relayed(lm, messages=[{"role": "user", "content": "x"}])

    assert requests[0]["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize("address", ["base_url", "api_base"])
async def test_streamed_call_to_a_custom_endpoint_sends_no_stream_options(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """A user's own endpoint can refuse the field, so a call to it keeps the request it always got."""
    requests = _stream(monkeypatch, [{"content": "hi"}])
    lm = MeteredLM(model="openai/m", api_key="test", cache=False, **{address: "https://llm.example.com/v1"})

    await _relayed(lm, messages=[{"role": "user", "content": "x"}])

    assert "stream_options" not in requests[0]


async def test_streamed_call_through_the_budget_relay_sends_no_stream_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """The relay can forward to a user's own endpoint, which can refuse the field, and it meters the reply itself."""
    requests = _stream(monkeypatch, [{"content": "hi"}])
    route = {"url": "https://relay.example.com/v1", "model": "route-id", "token": "test"}
    config = ModelConfig(name="openai/m", extra={ROUTE_KEY: route})
    lm = build_language_model(config, disable_cache=True)

    await _relayed(lm, messages=[{"role": "user", "content": "x"}])

    assert requests[0]["model"] == "litellm_proxy/route-id"
    assert "stream_options" not in requests[0]


async def test_whole_reply_call_sends_no_stream_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """A call that does not stream sends no stream options, which hosts refuse without a stream."""
    requests: list[dict[str, Any]] = []

    def completion(**request: Any) -> litellm.ModelResponse:
        """Answer one call.

        Args:
            **request: The provider request.

        Returns:
            The reply.
        """
        requests.append(request)
        return litellm.ModelResponse(model="m", choices=[{"message": {"role": "assistant", "content": "hi"}}])

    monkeypatch.setattr(litellm, "completion", completion)
    lm = MeteredLM(model="openrouter/x/y", api_key="test", cache=False)

    lm(messages=[{"role": "user", "content": "x"}])

    assert "stream_options" not in requests[0]
