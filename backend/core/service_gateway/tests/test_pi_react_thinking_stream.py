"""Tests that the Pi relay streams a model's thinking live, in every provider shape.

Providers send thinking as ``reasoning_content``, ``reasoning``,
``reasoning_details`` or an inline ``<think>`` block in the content. Each
piece must reach Pi as ``reasoning_content`` while the model writes, so the
chat's thinking row fills in like a tool row.
"""

from __future__ import annotations

import json
from typing import Any

import dspy
import dspy.clients.lm
import litellm
import pytest
from anyio.from_thread import run as run_from_thread
from litellm.types.utils import Choices, Delta, Message, ModelResponse, ModelResponseStream, StreamingChoices

from core.service_gateway.agents.pi_react import PARSE_RETRY_ATTEMPTS, AgentReplyFormatError, _InlineThinking
from core.service_gateway.language_models import MeteredLM
from core.service_gateway.tests.test_pi_react import (
    _REPLY,
    _handlers,
    _program,
    _ScriptedLM,
    _text_calls,
    _TextLM,
)

_CALL = _text_calls(("_lookup", {"name": "a"}))


def _send(deltas: list[Delta]) -> None:
    """Send stream chunks to the active stream, one chunk for each delta.

    Args:
        deltas: The deltas, in order.
    """
    send = dspy.settings.send_stream
    if send is not None:
        for delta in deltas:
            run_from_thread(send.send, ModelResponseStream(choices=[StreamingChoices(delta=delta)]))


class _DeltaTextLM(_TextLM):
    """A text-protocol LM that streams fixed deltas, then returns the whole reply."""

    def __init__(self, deltas: list[Delta], text: str) -> None:
        """Store the deltas and the reply.

        Args:
            deltas: The stream chunks' deltas.
            text: The whole reply text.
        """
        super().__init__([text])
        self._deltas = deltas

    def forward(self, prompt=None, messages=None, **kwargs):
        """Stream the deltas, then return the reply.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped text response.
        """
        _send(self._deltas)
        return super().forward(prompt=prompt, messages=messages, **kwargs)


class _DeltaNativeLM(_ScriptedLM):
    """A native tool-call LM that streams fixed deltas, then returns the scripted reply."""

    def __init__(self, deltas: list[Delta]) -> None:
        """Store the deltas.

        Args:
            deltas: The stream chunks' deltas.
        """
        super().__init__([("_lookup", {"name": "a"})])
        self._deltas = deltas

    def forward(self, prompt=None, messages=None, **kwargs):
        """Stream the deltas, then return the reply.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped response.
        """
        _send(self._deltas)
        return super().forward(prompt=prompt, messages=messages, **kwargs)


async def _deltas(lm: dspy.BaseLM) -> list[dict[str, Any]]:
    """Run one model call through the relay and return the deltas that Pi gets.

    Args:
        lm: The turn's LM.

    Returns:
        The delta of each relayed chunk, in order.
    """
    handlers, _ = _handlers(lm)
    chunks = [json.loads(chunk) async for chunk in handlers.complete({"messages": [], "tools": []})]
    return [chunk["choices"][0]["delta"] for chunk in chunks]


def _thinking(deltas: list[dict[str, Any]]) -> list[str]:
    """Return the thinking pieces of the relayed deltas.

    Args:
        deltas: The relayed deltas.

    Returns:
        Each non-empty ``reasoning_content``, in order.
    """
    return [delta["reasoning_content"] for delta in deltas if delta.get("reasoning_content")]


@pytest.mark.parametrize(
    "deltas",
    [
        [Delta(reasoning_content="I ne"), Delta(reasoning_content="ed a.")],
        [Delta(reasoning="I ne"), Delta(reasoning="ed a.")],
        [
            Delta(reasoning_details=[{"type": "reasoning.text", "text": "I ne"}]),
            Delta(reasoning_details=[{"type": "reasoning.summary", "summary": "ed a."}]),
        ],
    ],
    ids=["reasoning_content", "reasoning", "reasoning_details"],
)
async def test_text_route_streams_each_thinking_field_piece_by_piece(deltas: list[Delta]) -> None:
    """Every thinking field reaches Pi in pieces before the tool call, and only once."""
    relayed = await _deltas(_DeltaTextLM([*deltas, Delta(content=_CALL)], _CALL))

    assert _thinking(relayed) == ["I ne", "ed a."]
    first_call = next(index for index, delta in enumerate(relayed) if delta.get("tool_calls"))
    assert all(delta.get("reasoning_content") is None for delta in relayed[first_call:])


async def test_text_route_streams_inline_think_as_thinking_split_across_chunks() -> None:
    """An inline ``<think>`` block streams as thinking, also when a tag falls across two chunks."""
    pieces = ["\n<thi", "nk>I ne", "ed a.</th", "ink>\n\n", _CALL]

    relayed = await _deltas(_DeltaTextLM([Delta(content=piece) for piece in pieces], "".join(pieces)))

    assert "".join(_thinking(relayed)) == "I need a."
    assert len(_thinking(relayed)) >= 2, "the thinking streams in more than one piece"
    calls = [delta for delta in relayed if delta.get("tool_calls")]
    assert calls, relayed
    assert calls[0]["tool_calls"][0]["function"]["name"] == "_lookup"
    assert not any("think>" in (delta.get("content") or "") for delta in relayed)


async def test_native_route_shows_reasoning_details_as_thinking() -> None:
    """Pi shows only ``reasoning_content`` as thinking, so a details block gets a copy there."""
    details = [{"type": "reasoning.text", "text": "I need a."}]

    relayed = await _deltas(_DeltaNativeLM([Delta(reasoning_details=details)]))

    assert relayed[0]["reasoning_content"] == "I need a."
    assert relayed[0]["reasoning_details"] == details


async def test_native_route_keeps_reasoning_content_unchanged() -> None:
    """A chunk that already has ``reasoning_content`` reaches Pi as it came."""
    relayed = await _deltas(_DeltaNativeLM([Delta(reasoning_content="I need a.")]))

    assert _thinking(relayed) == ["I need a."]


@pytest.mark.parametrize(
    ("pieces", "thinking", "content"),
    [
        (["<think>a", "b</think>c"], "ab", "c"),
        (["  <thinking>", "a</thinking>", "b"], "a", "b"),
        (["<b>bold</b>"], "", "<b>bold</b>"),
        (["<thi", "s is"], "", "<this is"),
        (["Hello <think>x</think>"], "", "Hello <think>x</think>"),
        (["<think>cut off"], "cut off", ""),
    ],
    ids=["think", "thinking-tag", "other-tag", "tag-like-start", "not-leading", "unclosed"],
)
def test_inline_thinking_splits_only_a_leading_think_block(pieces: list[str], thinking: str, content: str) -> None:
    """Only a ``<think>`` block at the reply's start is thinking; other text stays content."""
    inline = _InlineThinking()
    parts = [inline.feed(piece) for piece in pieces] + [inline.flush()]

    assert "".join(part[0] for part in parts) == thinking
    assert "".join(part[1] for part in parts) == content


class _ResampledTextLM(_TextLM):
    """A text-protocol LM that streams fixed deltas on each call, one list per call."""

    def __init__(self, calls: list[tuple[list[Delta], str, str | None]], **kwargs: Any) -> None:
        """Store each call's deltas, reply and finish reason.

        Args:
            calls: ``(deltas, text, finish_reason)`` for each expected call.
                The finish reason goes on the last streamed chunk.
            **kwargs: LM kwargs, such as ``max_tokens``.
        """
        super().__init__([text for _, text, _ in calls])
        self.kwargs.update(kwargs)
        self._calls = [(deltas, finish) for deltas, _, finish in calls]

    def forward(self, prompt=None, messages=None, **kwargs):
        """Stream this call's deltas, then return its reply.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped text response.
        """
        deltas, finish = self._calls.pop(0)
        send = dspy.settings.send_stream
        for index, delta in enumerate(deltas):
            last = index == len(deltas) - 1
            chunk = ModelResponseStream(choices=[StreamingChoices(delta=delta, finish_reason=finish if last else None)])
            run_from_thread(send.send, chunk)
        return super().forward(prompt=prompt, messages=messages, **kwargs)


async def test_text_resample_shows_its_thinking_once() -> None:
    """A resample after a reply that did not parse must not show the same thought again."""
    lm = _ResampledTextLM(
        [
            ([Delta(reasoning_content="I need a.")], "no protocol here", None),
            ([Delta(reasoning_content="I need a.")], _CALL, None),
        ]
    )

    relayed = await _deltas(lm)

    assert _thinking(relayed) == ["I need a."]
    assert any(delta.get("tool_calls") for delta in relayed)


async def test_text_resample_after_cut_off_reply_doubles_the_output_limit() -> None:
    """A reply cut off at its output limit is resampled with twice the limit, up to the cap."""
    cut = ([Delta(reasoning_content="long thought")], "", "length")
    lm = _ResampledTextLM([cut, cut, ([], _CALL, None)], max_tokens=4000)

    await _deltas(lm)

    # The first call keeps the LM's own limit, so only resamples carry one.
    assert [request.get("max_tokens") for request in lm.requests] == [None, 8000, 16000]


async def test_text_reply_cut_off_every_time_names_the_output_limit() -> None:
    """When every attempt is cut off, the error says so, not only that the reply did not parse."""
    cut = ([Delta(reasoning_content="long thought")], "", "length")
    lm = _ResampledTextLM([cut, cut, cut], max_completion_tokens=8000)

    with pytest.raises(AgentReplyFormatError, match="output limit of 16000 tokens"):
        await _deltas(lm)

    assert [request.get("max_completion_tokens") for request in lm.requests] == [None, 16000, 16000]


async def test_text_reply_cut_off_every_time_with_thinking_blames_the_thinking() -> None:
    """When every attempt is cut off and thought, the error gives the true count and blames the thinking."""
    cut = ([Delta(reasoning_content="long thought")], "", "length")
    lm = _ResampledTextLM([cut, cut, cut], max_tokens=4000)

    with pytest.raises(AgentReplyFormatError) as error:
        await _deltas(lm)

    assert "on 3 of 3 attempts" in str(error.value)
    assert "Its thinking used up the room" in str(error.value)
    assert str(error.value).endswith("Choose a lower thinking effort or another model.")


async def test_text_reply_cut_off_only_on_the_last_attempt_counts_one_and_does_not_blame_thinking() -> None:
    """Only the last attempt is cut off and none thought, so the error says one cut and does not blame thinking."""
    broken = "[[ ## tool_calls ## ]]\n{bro"
    lm = _ResampledTextLM(
        [([Delta(content=broken)], broken, None)] * 2 + [([Delta(content=broken)], broken, "length")],
        max_tokens=4000,
    )

    with pytest.raises(AgentReplyFormatError, match="output limit") as error:
        await _deltas(lm)

    assert "on 1 of 3 attempts" in str(error.value)
    assert "thinking used up" not in str(error.value)
    assert str(error.value).endswith("attempts. Choose another model.")


async def test_text_reply_cut_off_in_its_thought_on_the_last_attempt_is_not_the_reply() -> None:
    """A thought cut at the output limit is not final prose: the turn fails with the output-limit error."""
    broken = "[[ ## tool_calls ## ]]\n{bro"
    partial = "[[ ## next_thought ## ]]\nI will first read the config and then"
    lm = _ResampledTextLM(
        [([Delta(content=broken)], broken, None)] * 2 + [([Delta(content=partial)], partial, "length")],
        max_tokens=4000,
    )
    handlers, _ = _handlers(lm)

    with pytest.raises(AgentReplyFormatError, match="output limit"):
        async for chunk in handlers.complete({"messages": [], "tools": []}):
            assert not json.loads(chunk)["choices"][0]["delta"].get("content"), chunk


async def test_text_reply_cut_off_at_the_step_limit_is_resampled_not_the_reply() -> None:
    """At the step limit a cut-off thought is not the turn's text; the resample's submit answers."""
    partial = "[[ ## next_thought ## ]]\nI will first read the config and then"
    submit = _text_calls(("submit", {_REPLY: "Done."}))
    lm = _ResampledTextLM([([Delta(content=partial)], partial, "length"), ([Delta(content=submit)], submit, None)])
    handlers, _ = _handlers(lm, program=_program(max_iters=0))

    relayed = [
        json.loads(chunk)["choices"][0]["delta"] async for chunk in handlers.complete({"messages": [], "tools": []})
    ]

    assert not any(delta.get("content") for delta in relayed)
    assert any(delta.get("tool_calls") for delta in relayed)
    assert len(lm.requests) == 2


async def test_text_resample_after_shown_thinking_shows_no_more_thinking() -> None:
    """Only the first attempt that shows thinking shows it: a resample's next_thought text stays quiet too."""
    first = "[[ ## next_thought ## ]]\nI need a.\n\n[[ ## tool_calls ## ]]\n{bro"
    second = f"[[ ## next_thought ## ]]\nA second take.\n\n{_CALL}"
    lm = _ResampledTextLM(
        [
            ([Delta(reasoning_content="Raw thought."), Delta(content=first)], first, None),
            ([Delta(reasoning_content="Raw again."), Delta(content=second)], second, None),
        ]
    )

    relayed = await _deltas(lm)

    assert "".join(_thinking(relayed)) == "Raw thought.I need a."
    assert any(delta.get("tool_calls") for delta in relayed)


async def test_text_thought_streams_word_by_word_before_its_call() -> None:
    """A thought before a call reaches Pi in several pieces while the model writes, before the call."""
    text = f"[[ ## next_thought ## ]]\nI will look up the name first.\n\n{_CALL}"
    lm = _DeltaTextLM([Delta(content=text[at : at + 6]) for at in range(0, len(text), 6)], text)

    relayed = await _deltas(lm)

    pieces = [i for i, delta in enumerate(relayed) if delta.get("reasoning_content")]
    first_call = next(i for i, delta in enumerate(relayed) if delta.get("tool_calls"))
    assert len(pieces) > 3
    assert pieces[-1] < first_call
    assert "".join(_thinking(relayed)) == "I will look up the name first."


async def test_thought_only_reply_before_the_limit_streams_live_and_is_the_reply() -> None:
    """Before the limit a thought streams live as thinking; with no call it is also the reply.

    The chat hides a last thinking row that repeats the reply (SKY-1313).
    """
    text = "[[ ## next_thought ## ]]\nThe answer is 42."
    lm = _ResampledTextLM([([Delta(content=text)], text, None)] * (PARSE_RETRY_ATTEMPTS + 1))

    relayed = await _deltas(lm)

    assert "".join(_thinking(relayed)) == "The answer is 42."
    assert "".join(delta.get("content") or "" for delta in relayed) == "The answer is 42."


class _CutCacheLM(_TextLM):
    """A text-protocol LM whose replies come from the cache: no chunk streams, and each stopped at the limit."""

    def forward(self, prompt=None, messages=None, **kwargs):
        """Return the next reply with the ``length`` finish reason.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped text response.
        """
        response = super().forward(prompt=prompt, messages=messages, **kwargs)
        response.choices[0].finish_reason = "length"
        return response


async def test_cache_hit_cut_off_reply_is_not_the_reply() -> None:
    """A cached reply that stopped at the output limit is not prose, though no chunk streamed."""
    lm = _CutCacheLM(["I will first read the config and then"] * (PARSE_RETRY_ATTEMPTS + 1))

    with pytest.raises(AgentReplyFormatError, match="output limit"):
        await _deltas(lm)


async def test_metered_lm_cache_hit_cut_off_reply_is_not_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    """A production ``MeteredLM`` keeps no history, yet its unstreamed cut-off reply is still not prose."""

    def completion(**request: Any) -> ModelResponse:
        """Return a reply that stopped at the output limit.

        Args:
            **request: The LiteLLM request.

        Returns:
            The OpenAI-shaped response.
        """
        message = Message(role="assistant", content="I will first read the config and then")
        return ModelResponse(model=request["model"], choices=[Choices(message=message, finish_reason="length")])

    # Like a cache hit, the call streams no chunk and returns the whole response.
    monkeypatch.setattr(dspy.clients.lm, "_get_stream_completion_fn", lambda *args, **kwargs: None)
    monkeypatch.setattr(litellm, "completion", completion)
    lm = MeteredLM(model="openai/skynet-text-protocol-test", cache=False, max_tokens=100)

    with pytest.raises(AgentReplyFormatError, match="output limit"):
        await _deltas(lm)
    assert lm.history == []
    assert lm.last_finish_reason == "length"


@pytest.mark.parametrize(("name", "is_call"), [("_lookup", True), ("Bob", False)], ids=["tool", "not-a-tool"])
async def test_fenced_json_call_to_a_tool_is_not_the_reply(name: str, is_call: bool) -> None:
    """A plan with a fenced JSON call to a turn tool is a broken call; a fence with another name stays prose."""
    text = f'I will look up a now.\n```json\n{{"name": "{name}", "args": {{"name": "a"}}}}\n```'
    lm = _TextLM([text] * (PARSE_RETRY_ATTEMPTS + 1))

    if is_call:
        with pytest.raises(AgentReplyFormatError, match="tool-call text protocol"):
            await _deltas(lm)
    else:
        relayed = await _deltas(lm)
        assert "".join(delta.get("content") or "" for delta in relayed) == text


def _inline_prose_lm(text: str) -> _ResampledTextLM:
    """Build an LM that streams the same reply with inline thinking on every attempt.

    Args:
        text: The whole reply, which starts with a ``<think>`` block.

    Returns:
        The LM.
    """
    return _ResampledTextLM([([Delta(content=text)], text, None)] * (PARSE_RETRY_ATTEMPTS + 1))


async def test_prose_reply_after_inline_thinking_is_only_the_prose() -> None:
    """A prose reply ends the turn without its ``<think>`` block, and the thinking shows once."""
    relayed = await _deltas(_inline_prose_lm("<think>I should just answer.</think>\n\nHello there"))

    assert "".join(delta.get("content") or "" for delta in relayed) == "Hello there"
    assert _thinking(relayed) == ["I should just answer."]


async def test_protocol_marker_inside_inline_thinking_is_not_a_field() -> None:
    """A marker that the thinking only mentions does not fail the turn or become a field."""
    text = "<think>I must not write [[ ## completed ## ]] here.</think>\n\nHello there"

    relayed = await _deltas(_inline_prose_lm(text))

    assert "".join(delta.get("content") or "" for delta in relayed) == "Hello there"


@pytest.mark.parametrize("after", ["</think>\n\nI am done.", ""], ids=["prose-after", "cut-off"])
async def test_forced_submit_ignores_a_call_inside_inline_thinking(after: str) -> None:
    """A submit call that only the ``<think>`` block holds is not the forced submit's answer."""
    thought = _text_calls(("submit", {_REPLY: "Wrong."}))
    handlers, _ = _handlers(_TextLM([f"<think>\n{thought}\n{after}"]))

    await handlers.force_submit("")

    assert handlers.outputs is None


async def test_cache_hit_prose_reply_shows_its_inline_thinking_once() -> None:
    """A cache hit streams nothing, so its ``<think>`` block shows once as thinking, apart from the prose."""
    text = "<think>I should just answer.</think>\n\nHello there"

    relayed = await _deltas(_TextLM([text] * (PARSE_RETRY_ATTEMPTS + 1)))

    assert "".join(delta.get("content") or "" for delta in relayed) == "Hello there"
    assert _thinking(relayed) == ["I should just answer."]
