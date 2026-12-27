"""Tests that the Pi relay streams a model's thinking live, in every provider shape.

Providers send thinking as ``reasoning_content``, ``reasoning`` or
``reasoning_details``. Each piece must reach Pi as ``reasoning_content``
while the model writes, so the chat's thinking row fills in like a tool row.
"""

from __future__ import annotations

import json
from typing import Any

import dspy
import dspy.clients.lm
import litellm
import pytest
from anyio.from_thread import run as run_from_thread
from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

from core.service_gateway.tests.test_pi_react import _REPLY, _handlers, _ScriptedLM

# Pi's own record of the first reply's call; the scripted LM streams no call chunk.
_CALL = [{"id": "c1", "type": "function", "function": {"name": "_lookup", "arguments": '{"name": "a"}'}}]


def _send(deltas: list[Delta]) -> None:
    """Send stream chunks to the active stream, one chunk for each delta.

    Args:
        deltas: The deltas, in order.
    """
    send = dspy.settings.send_stream
    if send is not None:
        for delta in deltas:
            run_from_thread(send.send, ModelResponseStream(choices=[StreamingChoices(delta=delta)]))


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
async def test_native_route_streams_each_thinking_field_piece_by_piece(deltas: list[Delta]) -> None:
    """Every thinking field reaches Pi as ``reasoning_content``, one piece for each chunk."""
    relayed = await _deltas(_DeltaNativeLM(deltas))

    assert _thinking(relayed) == ["I ne", "ed a."]


async def test_native_route_moves_inline_think_into_thinking() -> None:
    """Pi has no ``<think>`` handling, so a leading inline block reaches it as thinking, not as the reply (SKY-1330)."""
    relayed = await _deltas(
        _DeltaNativeLM([Delta(content="<thi"), Delta(content="nk>I need a.</th"), Delta(content="ink>Answer")])
    )

    assert "".join(_thinking(relayed)) == "I need a."
    assert "".join(delta.get("content") or "" for delta in relayed) == "Answer"


@pytest.mark.parametrize("tag", ["</mm:think>", "</think>", "</thinking>"])
async def test_native_route_drops_a_leading_closing_tag_with_no_opening_tag(tag: str) -> None:
    """A host that moves the thinking to its own field can leave the closing tag in front of the reply (SKY-1747)."""
    relayed = await _deltas(
        _DeltaNativeLM(
            [Delta(reasoning_content="I need a."), Delta(content=tag[:4]), Delta(content=f"{tag[4:]}Answer")]
        )
    )

    assert "".join(_thinking(relayed)) == "I need a."
    assert "".join(delta.get("content") or "" for delta in relayed) == "Answer"


@pytest.mark.parametrize("tag", ["</mm:think>", "</think>", "</thinking>"])
async def test_native_route_drops_a_closing_tag_that_is_the_whole_content(tag: str) -> None:
    """A turn whose content is only the leftover tag shows no text."""
    relayed = await _deltas(_DeltaNativeLM([Delta(reasoning_content="I need a."), Delta(content=tag)]))

    assert "".join(_thinking(relayed)) == "I need a."
    assert "".join(delta.get("content") or "" for delta in relayed) == ""


async def test_native_route_moves_a_minimax_think_block_into_thinking() -> None:
    """The ``<mm:think>`` form of an inline block is thinking too."""
    relayed = await _deltas(_DeltaNativeLM([Delta(content="<mm:th"), Delta(content="ink>I need a.</mm:think>Answer")]))

    assert "".join(_thinking(relayed)) == "I need a."
    assert "".join(delta.get("content") or "" for delta in relayed) == "Answer"


async def test_a_closing_tag_later_in_the_reply_stays() -> None:
    """Only a tag in front of the reply is a leftover; one in the text is the reply's own."""
    relayed = await _deltas(_DeltaNativeLM([Delta(content="Use </think> to end.")]))

    assert "".join(delta.get("content") or "" for delta in relayed) == "Use </think> to end."


async def test_held_text_reaches_pi_when_the_stream_ends_with_no_finish_reason() -> None:
    """A short reply that looks like the start of a tag is not lost when the host sends no finish_reason."""
    relayed = await _deltas(_DeltaNativeLM([Delta(content="<")]))

    assert "".join(delta.get("content") or "" for delta in relayed) == "<"


async def test_held_thinking_reaches_pi_when_the_stream_ends_inside_the_block() -> None:
    """A tail held back as a possible closing tag goes out as thinking when the stream ends."""
    relayed = await _deltas(_DeltaNativeLM([Delta(content="<think>I need a.</thi")]))

    assert "".join(_thinking(relayed)) == "I need a.</thi"
    assert not "".join(delta.get("content") or "" for delta in relayed)


@pytest.mark.parametrize(
    ("open_tag", "close_tag"),
    [("<think>", "</think>"), ("<thinking>", "</thinking>"), ("<mm:think>", "</mm:think>")],
)
async def test_inline_think_goes_back_to_the_model_in_front_of_the_reply(open_tag: str, close_tag: str) -> None:
    """Pi returns the moved block as ``reasoning_content``; the next call gets it inline, as the model wrote it."""
    lm = _DeltaNativeLM([Delta(content=f"{open_tag}I need a.{close_tag}Looking")])
    lm._script.append("Done")
    handlers, _ = _handlers(lm)
    _ = [chunk async for chunk in handlers.complete({"messages": [], "tools": []})]
    pi_history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Looking", "reasoning_content": "I need a.", "tool_calls": _CALL},
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]

    _ = [chunk async for chunk in handlers.complete({"messages": pi_history, "tools": []})]

    replayed = [m for m in lm.requests[1]["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
    assert replayed[-1]["content"] == f"{open_tag}I need a.{close_tag}\nLooking"
    assert "reasoning_content" not in replayed[-1]


async def test_native_reasoning_goes_back_in_its_own_field() -> None:
    """Thinking that came in the native channel goes back as ``reasoning_content``, not in the content."""
    lm = _DeltaNativeLM([Delta(reasoning_content="I need a.")])
    lm._script.append("Done")
    handlers, _ = _handlers(lm)
    _ = [chunk async for chunk in handlers.complete({"messages": [], "tools": []})]
    pi_history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "reasoning_content": "I need a.", "tool_calls": _CALL},
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]

    _ = [chunk async for chunk in handlers.complete({"messages": pi_history, "tools": []})]

    replayed = [m for m in lm.requests[1]["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
    assert "<think>" not in (replayed[-1]["content"] or "")
    assert replayed[-1]["reasoning_content"] == "I need a."


async def test_only_the_inline_part_goes_back_when_a_reply_has_both() -> None:
    """Pi returns native and inline thinking in one field; each part goes back in its own place."""
    lm = _DeltaNativeLM([Delta(reasoning_content="Native plan. "), Delta(content="<think>I need a.</think>Looking")])
    lm._script.append("Done")
    handlers, _ = _handlers(lm)
    _ = [chunk async for chunk in handlers.complete({"messages": [], "tools": []})]
    pi_history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Looking", "reasoning_content": "Native plan. I need a.", "tool_calls": _CALL},
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]

    _ = [chunk async for chunk in handlers.complete({"messages": pi_history, "tools": []})]

    replayed = [m for m in lm.requests[1]["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
    assert replayed[-1]["content"] == "<think>I need a.</think>\nLooking"
    assert replayed[-1]["reasoning_content"] == "Native plan."


class _PerCallDeltaLM(_ScriptedLM):
    """A native tool-call LM that streams its own deltas on each call."""

    def __init__(self, calls: list[list[Delta]]) -> None:
        """Store the deltas of each call.

        Args:
            calls: The stream chunks' deltas, one list per call.
        """
        super().__init__([("_lookup", {"name": "a"}), ("_lookup", {"name": "b"}), "Done"])
        self._calls = calls

    def forward(self, prompt=None, messages=None, **kwargs):
        """Stream this call's deltas, then return the reply.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped response.
        """
        _send(self._calls.pop(0) if self._calls else [])
        return super().forward(prompt=prompt, messages=messages, **kwargs)


async def test_a_reply_keeps_its_native_thought_that_ends_like_another_replys_inline_block() -> None:
    """Only a reply's own inline block is split out; another reply's block never cuts its native thinking."""
    lm = _PerCallDeltaLM(
        [[Delta(content="<think>I need a.</think>Looking")], [Delta(reasoning_content="Plan. I need a.")]]
    )
    handlers, _ = _handlers(lm)
    first = [{"role": "user", "content": "hi"}]
    _ = [chunk async for chunk in handlers.complete({"messages": first, "tools": []})]
    second = [
        *first,
        {"role": "assistant", "content": "Looking", "reasoning_content": "I need a.", "tool_calls": _CALL},
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]
    _ = [chunk async for chunk in handlers.complete({"messages": second, "tools": []})]
    call_b = [{"id": "c2", "type": "function", "function": {"name": "_lookup", "arguments": '{"name": "b"}'}}]
    third = [
        *second,
        {"role": "assistant", "content": None, "reasoning_content": "Plan. I need a.", "tool_calls": call_b},
        {"role": "tool", "tool_call_id": "c2", "content": "b"},
    ]

    _ = [chunk async for chunk in handlers.complete({"messages": third, "tools": []})]

    replayed = [m for m in lm.requests[2]["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
    assert replayed[0]["content"] == "<think>I need a.</think>\nLooking"
    assert "<think>" not in (replayed[1]["content"] or "")
    assert replayed[1]["reasoning_content"] == "Plan. I need a."


async def test_reasoning_details_go_back_as_pi_sends_them() -> None:
    """After a reply with ``reasoning_details`` (OpenRouter), Pi sends back only that field; it is kept."""
    details = [{"type": "reasoning.text", "text": "I need a.", "format": "unknown", "index": 0}]
    lm = _DeltaNativeLM([Delta(reasoning_details=details)])
    lm._script.append("Done")
    handlers, _ = _handlers(lm)
    _ = [chunk async for chunk in handlers.complete({"messages": [], "tools": []})]
    pi_history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "reasoning_details": details, "tool_calls": _CALL},
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]

    _ = [chunk async for chunk in handlers.complete({"messages": pi_history, "tools": []})]

    replayed = [m for m in lm.requests[1]["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
    assert replayed[-1]["reasoning_details"] == details


class _RefusesThinkingLM(_ScriptedLM):
    """An LM whose host answers 400 to an assistant message with thinking fields, as Groq does."""

    def forward(self, prompt=None, messages=None, **kwargs):
        """Refuse a request whose history has thinking, else answer as scripted.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped response.

        Raises:
            litellm.BadRequestError: When an assistant message has ``reasoning_content``.
        """
        if any("reasoning_content" in message for message in messages or []):
            self.requests.append({"messages": messages, **kwargs})
            raise litellm.BadRequestError(
                "property 'reasoning_content' is unsupported, did you mean 'reasoning'?",
                model="byok",
                llm_provider="openai",
            )
        return super().forward(prompt=prompt, messages=messages, **kwargs)


async def test_host_that_refuses_thinking_gets_the_history_without_it() -> None:
    """A host that rejects the thinking fields gets one retry without them, and no thinking after it."""
    lm = _RefusesThinkingLM(["Looking", "Done"])
    handlers, _ = _handlers(lm)
    pi_history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "reasoning_content": "I need a.", "tool_calls": _CALL},
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]

    _ = [chunk async for chunk in handlers.complete({"messages": pi_history, "tools": []})]
    _ = [chunk async for chunk in handlers.complete({"messages": pi_history, "tools": []})]

    assert len(lm.requests) == 3
    assert all("reasoning_content" not in m for request in lm.requests[1:] for m in request["messages"])
    assert not any("reasoning_content" in m for m in handlers._tail)


async def test_forced_submit_retries_without_thinking_when_the_host_refuses_it() -> None:
    """The forced submit call also drops thinking that the host rejects."""
    lm = _RefusesThinkingLM([("submit", {_REPLY: "done"})])
    handlers, _ = _handlers(lm)
    handlers._tail = [
        {"role": "assistant", "content": None, "reasoning_content": "I need a.", "tool_calls": _CALL},
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]

    await handlers.force_submit("")

    assert len(lm.requests) == 2
    assert all("reasoning_content" not in m for m in lm.requests[1]["messages"])


class _NativeAndInlineLM(_ScriptedLM):
    """A native tool-call LM that streams nothing and returns native thinking beside an inline block."""

    def forward(self, prompt=None, messages=None, **kwargs):
        """Return the scripted reply with native thinking added.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped response.
        """
        response = super().forward(prompt=prompt, messages=messages, **kwargs)
        response.choices[0].message.reasoning_content = "Native plan."
        return response


@pytest.mark.parametrize(
    ("open_tag", "close_tag"),
    [("<think>", "</think>"), ("<thinking>", "</thinking>"), ("<mm:think>", "</mm:think>")],
)
async def test_unstreamed_reply_splits_its_thinking_like_a_streamed_one(open_tag: str, close_tag: str) -> None:
    """A reply that did not stream (a cache hit) goes back like a streamed one: native and inline parts apart."""
    lm = _NativeAndInlineLM([(f"{open_tag}I need a.{close_tag}Looking", [("_lookup", {"name": "a"})]), "Done"])
    handlers, _ = _handlers(lm)
    relayed = [json.loads(chunk) async for chunk in handlers.complete({"messages": [], "tools": []})]
    thought = "".join(chunk["choices"][0]["delta"].get("reasoning_content") or "" for chunk in relayed)
    pi_history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Looking", "reasoning_content": thought, "tool_calls": _CALL},
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]

    _ = [chunk async for chunk in handlers.complete({"messages": pi_history, "tools": []})]

    assert thought == "Native plan.\nI need a."
    replayed = [m for m in lm.requests[1]["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
    assert replayed[-1]["content"] == f"{open_tag}I need a.{close_tag}\nLooking"
    assert replayed[-1]["reasoning_content"] == "Native plan."


async def test_native_route_keeps_a_plain_reply_unchanged() -> None:
    """A reply with no ``<think>`` block reaches Pi as it came."""
    relayed = await _deltas(_DeltaNativeLM([Delta(content="Plain "), Delta(content="answer")]))

    assert [delta.get("content") for delta in relayed] == ["Plain ", "answer"]
    assert _thinking(relayed) == []


@pytest.mark.parametrize(("reply", "shown"), [("</mm:think>Answer", "Answer"), ("</mm:think>", "")])
async def test_unstreamed_reply_drops_a_leading_closing_tag_with_no_opening_tag(reply: str, shown: str) -> None:
    """A whole reply loses the leftover tag too, and keeps its native thinking."""
    handlers, _ = _handlers(_NativeAndInlineLM([reply]))
    relayed = [json.loads(chunk) async for chunk in handlers.complete({"messages": [], "tools": []})]
    deltas = [chunk["choices"][0]["delta"] for chunk in relayed]

    assert "".join(delta.get("content") or "" for delta in deltas) == shown
    assert "".join(delta.get("reasoning_content") or "" for delta in deltas) == "Native plan."
