"""Tests for an :class:`AgentProgram` turn on the Pi harness.

A small in-process Pi stand-in drives :class:`ReactOnPi` the way Pi does: it
asks the model relay for a message, runs each tool call through the bridge and
stops when every result in a step ends the run. The real-Pi check lives in
``test_pi_bridge.py``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import shutil
import threading
import time
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import anyio
import anyio.to_thread
import dspy
import httpx
import litellm
import pytest
from anyio.from_thread import run as run_from_thread
from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices, Usage

from core.service_gateway.agents import deferred_tools, pi_react
from core.service_gateway.agents import generalist as generalist_module
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.approval_choices import approval_comments
from core.service_gateway.agents.code import AgentStoppedError, _require_answer
from core.service_gateway.agents.generalist import (
    ApprovalRegistry,
    WizardState,
    screen_nav_tools,
    screen_tools,
    tools_for,
)
from core.service_gateway.agents.pi_bridge import PiEventTranslator, ToolOutcome, _BridgeApp, run_pi_turn, turn_stopped
from core.service_gateway.agents.pi_react import ModelToolsUnsupportedError, ReactOnPi
from core.service_gateway.agents.steering import STEER_APPLIED_EVENT, SteerInbox
from core.service_gateway.agents.todo_tools import TODO_WRITE_TOOL, TodoState, todo_tool
from core.service_gateway.language_models import MeteredLM

_REPLY = "assistant_message"


def _note(call: int, calls: int, *, limit: bool = False) -> str:
    """Build the text that ends every model call's prompt.

    Args:
        call: The call's number in the turn.
        calls: The turn's call limit, ``max_iters + 1``.
        limit: Whether the call is the one at the step limit.

    Returns:
        The call count line, and the step-limit message at the limit.
    """
    count = pi_react._CALL_COUNT.format(call=call, calls=calls)
    return f"{count}\n\n{pi_react._STEP_LIMIT}" if limit else count


def _tool_message(name: str, args: dict[str, Any] | str, index: int) -> dict[str, Any]:
    """Build an assistant message that calls one tool.

    Args:
        name: The tool.
        args: Its arguments, or the raw arguments text.
        index: Makes the call id unique.

    Returns:
        The OpenAI message.
    """
    arguments = args if isinstance(args, str) else json.dumps(args)
    call = {"id": f"call_{index}", "type": "function", "function": {"name": name, "arguments": arguments}}
    return {"role": "assistant", "content": None, "tool_calls": [call]}


class _ScriptedLM(dspy.BaseLM):
    """An LM that records requests and answers with scripted tool calls or text."""

    def __init__(
        self,
        script: Iterable[
            tuple[str, dict[str, Any] | str] | str | list[tuple[str, dict]] | tuple[str, list[tuple[str, dict]]]
        ],
    ) -> None:
        """Store the script.

        Args:
            script: Per call: a ``(tool, args)`` pair, a list of them (one
                message with several calls), plain text, or a ``(text,
                [(tool, args), ...])`` pair (text beside calls).
        """
        # An OpenAI-style route: LiteLLM lists parallel_tool_calls for it.
        super().__init__(model="openai/scripted")
        self._script = list(script)
        self.requests: list[dict[str, Any]] = []

    @property
    def supports_function_calling(self) -> bool:
        """Report native tool-call support."""
        return True

    def forward(self, prompt=None, messages=None, **kwargs):
        """Record the request and return the next scripted message.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped response.
        """
        self.requests.append({"messages": messages, **kwargs})
        step = self._script.pop(0)
        if isinstance(step, str):
            message: dict[str, Any] = {"role": "assistant", "content": step}
            finish = "stop"
        else:
            content = None
            if isinstance(step, tuple) and isinstance(step[1], list):
                content, step = step
            calls = step if isinstance(step, list) else [step]
            message = {"role": "assistant", "content": content, "tool_calls": []}
            for name, args in calls:
                message["tool_calls"] += _tool_message(
                    name, args, len(self.requests) * 10 + len(message["tool_calls"])
                )["tool_calls"]
            finish = "tool_calls"
        return litellm.ModelResponse(
            model="scripted",
            choices=[{"index": 0, "finish_reason": finish, "message": message}],
            usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        )


def _merge(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge relayed stream chunks into one assistant message, as Pi's client does.

    Args:
        chunks: The parsed chunks.

    Returns:
        The assistant message.
    """
    text = ""
    calls: dict[int, dict[str, Any]] = {}
    for chunk in chunks:
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            text += delta.get("content") or ""
            for part in delta.get("tool_calls") or []:
                call = calls.setdefault(
                    part.get("index", 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                )
                call["id"] = part.get("id") or call["id"]
                function = part.get("function") or {}
                call["function"]["name"] += function.get("name") or ""
                call["function"]["arguments"] += function.get("arguments") or ""
    message: dict[str, Any] = {"role": "assistant", "content": text or None}
    if calls:
        message["tool_calls"] = [calls[index] for index in sorted(calls)]
    return message


def _call_parts(chunk: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the tool-call deltas of one relayed chunk.

    Args:
        chunk: The parsed chunk.

    Returns:
        Its tool-call deltas, in order.
    """
    return [
        part for choice in chunk.get("choices") or [] for part in (choice.get("delta") or {}).get("tool_calls") or []
    ]


_REAL_PI = os.environ.get("PI_BINARY") or shutil.which("pi")
_needs_pi = pytest.mark.skipif(not _REAL_PI, reason="needs the pinned pi binary (set PI_BINARY)")


async def _simulated_pi(
    *, binary: str, handlers: ReactOnPi, translator: PiEventTranslator, prompt: str, **_: Any
) -> None:
    """Run a turn the way Pi does, in process.

    Args:
        binary: Ignored.
        handlers: The turn's handlers.
        translator: Receives the events Pi would send.
        prompt: Pi's first user message.
        **_: Allow-list arguments, ignored.
    """
    tools = [{"type": "function", "function": spec} for spec in handlers.tool_specs()]
    messages: list[dict[str, Any]] = [{"role": "system", "content": "pi"}, {"role": "user", "content": prompt}]
    while True:
        translator.feed({"type": "turn_start"})
        chunks: list[dict[str, Any]] = []
        async for raw in handlers.complete({"messages": messages, "tools": tools}):
            chunks.append(json.loads(raw))
            for part in _call_parts(chunks[-1]):
                index = part.get("index", 0)
                if part.get("id"):
                    update = {"type": "toolcall_start", "contentIndex": index, "toolName": part["function"]["name"]}
                    translator.feed({"type": "message_update", "assistantMessageEvent": update})
                if arguments := (part.get("function") or {}).get("arguments"):
                    delta = {"type": "toolcall_delta", "contentIndex": index, "delta": arguments}
                    translator.feed({"type": "message_update", "assistantMessageEvent": delta})
        message = _merge(chunks)
        calls = message.get("tool_calls") or []
        for index in range(len(calls)):
            end = {"type": "toolcall_end", "contentIndex": index}
            translator.feed({"type": "message_update", "assistantMessageEvent": end})
        if not calls:
            if message["content"]:
                update = {"type": "text_delta", "contentIndex": 0, "delta": message["content"]}
                translator.feed({"type": "message_update", "assistantMessageEvent": update})
            content = [{"type": "text", "text": message["content"] or ""}]
            final = {"role": "assistant", "stopReason": "stop", "content": content}
            translator.feed({"type": "message_end", "message": final})
            break
        translator.feed({"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse"}})
        messages.append(message)
        outcomes = []
        for call in calls:
            outcome = await handlers.call_tool(call["function"]["name"], json.loads(call["function"]["arguments"]))
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": outcome.text})
            outcomes.append(outcome)
        if all(outcome.terminate for outcome in outcomes):
            break
    translator.feed({"type": "agent_settled"})


def _lookup(name: str) -> str:
    """Return a fixed value for any name.

    Args:
        name: The thing to look up.

    Returns:
        A constant string.
    """
    return f"value of {name}"


def _explode(name: str) -> str:
    """Fail every call.

    Args:
        name: Ignored.

    Raises:
        ValueError: Always.
    """
    raise ValueError("no such thing")


def _as_dict(name: str) -> dict[str, str]:
    """Return a structured result.

    Args:
        name: Echoed back.

    Returns:
        A dict result.
    """
    return {"name": name}


def _program(*, guard: Any = None, max_iters: int = 5) -> AgentProgram:
    """Build a small conversation loop with the setup agent's reply field.

    Args:
        guard: The submit guard, or ``None``.
        max_iters: The loop budget.

    Returns:
        The program.
    """
    signature = dspy.Signature(f"user_message: str -> {_REPLY}: str", "Be helpful.")
    return AgentProgram(signature, tools=[_lookup, _explode, _as_dict], max_iters=max_iters, submit_guard=guard)


def _handlers(
    lm: dspy.BaseLM, *, program: AgentProgram | None = None, inbox: SteerInbox | None = None
) -> tuple[ReactOnPi, list[dict]]:
    """Build the turn's handlers around a program.

    Args:
        lm: The turn's LM.
        program: The program; a fresh one when omitted.
        inbox: The steer inbox, or ``None``.

    Returns:
        The handlers and the list that receives the stream events.
    """
    events: list[dict] = []
    translator = PiEventTranslator(events.append, reply_tool="submit", reply_arg=_REPLY, pending_skip=frozenset())
    handlers = ReactOnPi(
        program or _program(), {"user_message": "hi"}, lm, translator=translator, output_field=_REPLY, steer_inbox=inbox
    )
    return handlers, events


async def _run(lm: dspy.BaseLM, **kwargs: Any) -> tuple[ReactOnPi, list[dict]]:
    """Run one simulated Pi turn.

    Args:
        lm: The turn's LM.
        **kwargs: As for :func:`_handlers`.

    Returns:
        The handlers after the turn and the stream events.
    """
    handlers, events = _handlers(lm, **kwargs)
    await _simulated_pi(binary="pi", handlers=handlers, translator=handlers._translator, prompt="hi")
    return handlers, events


async def test_prompt_is_the_programs_own_with_pis_tail_and_tools() -> None:
    """Pi's system and first user message give way to the program's prompt; its later messages follow."""
    lm = _ScriptedLM([("_lookup", {"name": "a"}), ("submit", {_REPLY: "done"})])
    handlers, _ = await _run(lm)

    assert handlers.reply == "done"
    first, second = lm.requests
    assert [message["role"] for message in first["messages"]] == ["system", "user"]
    assert "Be helpful." in first["messages"][0]["content"]
    assert first["messages"][1]["content"] == f"[[ ## user_message ## ]]\nhi\n\n{_note(1, 6)}"
    assert second["messages"][:2] == [first["messages"][0], {"role": "user", "content": "[[ ## user_message ## ]]\nhi"}]
    assert [message["role"] for message in second["messages"][2:]] == ["assistant", "tool", "user"]
    assert second["messages"][3]["content"] == "value of a"
    assert {tool["function"]["name"] for tool in first["tools"]} == {"_lookup", "_explode", "_as_dict", "submit"}
    assert first["parallel_tool_calls"] is False
    assert "tool_choice" not in first


def _tool_names(request: dict[str, Any]) -> set[str]:
    """Return the names of the tools in a model request.

    Args:
        request: The recorded request.

    Returns:
        The names.
    """
    return {tool["function"]["name"] for tool in request["tools"]}


async def test_a_large_tool_list_loads_on_demand(monkeypatch: pytest.MonkeyPatch) -> None:
    """A BYOK or managed turn sends only the core tools, and a found tool from the next request on.

    Args:
        monkeypatch: Lowers the size limit.
    """
    monkeypatch.setattr(deferred_tools, "_LIMIT_CHARS", 0)
    script = [("tool_search", {"query": "select:_lookup"}), ("_lookup", {"name": "a"}), ("submit", {_REPLY: "done"})]
    lm = _ScriptedLM(script)
    handlers, _ = await _run(lm)

    assert handlers.reply == "done"
    assert [_tool_names(request) for request in lm.requests] == [
        {"submit", "tool_search"},
        {"submit", "tool_search", "_lookup"},
        {"submit", "tool_search", "_lookup"},
    ]
    assert lm.requests[1]["messages"][3]["content"] == "Loaded: _lookup. Call them now."
    assert lm.requests[2]["messages"][5]["content"] == "value of a"


def test_a_tool_of_an_earlier_turn_stays_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The chat's traces name the tools that a follow-up turn loads without a search.

    Args:
        monkeypatch: Lowers the size limit.
    """
    monkeypatch.setattr(deferred_tools, "_LIMIT_CHARS", 0)
    signature = cast(Any, dspy.Signature)(f"history: dspy.History, user_message: str -> {_REPLY}: str", "Be helpful.")
    program = AgentProgram(signature, tools=[_lookup, _explode], max_iters=5)
    calls = dspy.ToolCalls.from_dict_list([{"name": "_lookup", "args": {"name": "a"}}])
    history = dspy.History(messages=[{"user_message": "earlier", "tool_calls": calls}, {_REPLY: "ok"}])
    translator = PiEventTranslator(lambda _event: None, reply_tool="submit", reply_arg=_REPLY, pending_skip=frozenset())
    handlers = ReactOnPi(
        program,
        {"user_message": "hi", "history": history},
        cast(Any, _ScriptedLM([])),
        translator=translator,
        output_field=_REPLY,
    )

    assert not handlers._deferred.waiting("_lookup")
    assert handlers._deferred.waiting("_explode")


async def test_turn_on_the_managed_gateway_marks_its_prompt_cache() -> None:
    """Each model call of a gateway Anthropic turn caches the program prompt and the steps before the last one."""
    lm = _ScriptedLM([("_lookup", {"name": "a"}), ("submit", {_REPLY: "done"})])
    lm.model = "litellm_proxy/anthropic/claude-test"
    handlers, _ = await _run(lm)

    assert handlers.reply == "done"
    first, second = lm.requests
    for request in (first, second):
        assert request["messages"][0]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    # The tool step ends with a text-less call and its result: the user message holds the breakpoint.
    assert second["messages"][1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert second["messages"][3]["content"] == "value of a"


async def test_turn_on_other_routes_sends_plain_messages() -> None:
    """A model the dispatcher would not mark gets the prompt as plain text."""
    lm = _ScriptedLM([("submit", {_REPLY: "done"})])
    await _run(lm)

    assert all(isinstance(message["content"], str) for message in lm.requests[0]["messages"])


@pytest.mark.parametrize("fails", [False, True])
async def test_an_approval_comment_follows_the_result_of_its_own_call(fails: bool) -> None:
    """The model reads what the user wrote with an approval, once, also when the tool fails.

    Args:
        fails: Whether the approved tool fails.
    """

    def save(name: str) -> str:
        """Act like a tool that the user approved with a comment.

        Args:
            name: The thing to save.

        Returns:
            The result.

        Raises:
            ValueError: When the test wants a failure.
        """
        if name == "a":
            comments = approval_comments.get()
            assert comments is not None
            comments.append("The user wrote: keep a copy")
        if fails:
            raise ValueError("no such thing")
        return "saved"

    signature = cast(Any, dspy.Signature)(f"user_message: str -> {_REPLY}: str", "Be helpful.")
    program = AgentProgram(signature, tools=[save])
    handlers, _ = _handlers(_ScriptedLM([]), program=program)

    first = await handlers.call_tool("save", {"name": "a"})
    second = await handlers.call_tool("save", {"name": "b"})

    assert first.is_error is fails
    assert ("no such thing" if fails else "saved") in first.text
    assert first.text.endswith("The user wrote: keep a copy")
    assert "keep a copy" not in second.text


async def test_tool_results_errors_and_unknown_tools() -> None:
    """A dict result travels as JSON; a failing or unknown tool is an error result the model reads."""
    handlers, _ = _handlers(_ScriptedLM([]))

    structured = await handlers.call_tool("_as_dict", {"name": "x"})
    failed = await handlers.call_tool("_explode", {"name": "x"})
    unknown = await handlers.call_tool("nope", {})

    assert json.loads(structured.text) == {"name": "x"}
    assert not structured.is_error
    assert failed.is_error
    assert failed.text.startswith("Execution error in _explode:")
    assert "no such thing" in failed.text
    assert unknown == ToolOutcome(
        "Unknown tool: nope. You can call: _lookup, _explode, _as_dict, submit.", is_error=True
    )


_ARTIFACT_HTML = '<section><h1>דוח</h1><p>Line "one"</p></section>\n' * 40


async def _artifact_turn(tool: str, lm: dspy.BaseLM) -> tuple[int, str]:
    """Run a turn whose model writes one artifact, then submits.

    Args:
        tool: The artifact tool the model calls.
        lm: The turn's LM.

    Returns:
        How many ``tool_args_patch`` events came before the tool ran, and
        the text of all the patches.
    """
    events: list[dict] = []
    patches_at_run: list[int] = []

    def artifact_tool(artifact_id: str, content: str) -> str:
        """Count the patches the pane got before the tool ran.

        Args:
            artifact_id: Ignored.
            content: Ignored.

        Returns:
            A fixed result.
        """
        patches_at_run.append(sum(event["event"] == "tool_args_patch" for event in events))
        return "saved"

    artifact_tool.__name__ = tool
    signature = dspy.Signature(f"user_message: str -> {_REPLY}: str", "Be helpful.")
    program = AgentProgram(signature, tools=[artifact_tool], max_iters=5)
    translator = PiEventTranslator(events.append, reply_tool="submit", reply_arg=_REPLY, pending_skip=frozenset())
    handlers = ReactOnPi(program, {"user_message": "hi"}, lm, translator=translator, output_field=_REPLY)
    await _simulated_pi(binary="pi", handlers=handlers, translator=translator, prompt="hi")
    return patches_at_run[0], "".join(event["data"]["chunk"] for event in events if event["event"] == "tool_args_patch")


@pytest.mark.parametrize("tool", ["create_artifact", "rewrite_artifact"])
async def test_artifact_content_from_a_whole_lm_output_reaches_the_pane_in_many_patches(tool: str) -> None:
    """An LM call that streams nothing still gives many ``tool_args_patch`` events before the tool runs."""
    lm = _ScriptedLM([(tool, {"artifact_id": "a1", "content": _ARTIFACT_HTML}), ("submit", {_REPLY: "done"})])

    patches, text = await _artifact_turn(tool, lm)

    assert patches >= 3
    assert text == _ARTIFACT_HTML


@pytest.mark.parametrize("tool", ["create_artifact", "rewrite_artifact"])
async def test_artifact_content_from_one_provider_chunk_reaches_the_pane_in_many_patches(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """A provider that streams the whole call in one chunk still gives many patches before the tool runs."""
    script = [
        _stream_chunks(tool, {"artifact_id": "a1", "content": _ARTIFACT_HTML}),
        _stream_chunks("submit", {_REPLY: "done"}),
    ]

    async def fake_acompletion(**request: Any) -> AsyncIterator[ModelResponseStream]:
        """Stream the next scripted response.

        Args:
            **request: The provider request.

        Returns:
            An async chunk iterator.
        """
        chunks = script.pop(0)

        async def stream() -> AsyncIterator[ModelResponseStream]:
            """Yield the chunks.

            Yields:
                Stream chunks.
            """
            for chunk in chunks:
                yield chunk

        return stream()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)

    patches, text = await _artifact_turn(tool, MeteredLM(model="openai/gpt-4o-mini", cache=False))

    assert patches >= 3
    assert text == _ARTIFACT_HTML


def test_long_tool_call_chunk_is_sliced_with_its_fields_kept_once() -> None:
    """Slices rebuild the same call; the text and ids come first, the finish reason and usage last."""
    arguments = json.dumps({"content": "א" * 2000}, ensure_ascii=False)
    call = {"index": 0, "id": "c1", "type": "function", "function": {"name": "create_artifact", "arguments": arguments}}
    delta = {"role": "assistant", "content": "", "tool_calls": [call]}
    chunk = {"id": "r", "choices": [{"index": 0, "delta": delta, "finish_reason": "tool_calls"}], "usage": {"n": 1}}

    pieces = pi_react._sliced(chunk, {})

    assert len(pieces) >= 3
    assert _merge(pieces)["tool_calls"] == [{key: value for key, value in call.items() if key != "index"}]
    assert pieces[0]["choices"][0]["delta"]["role"] == "assistant"
    assert all("id" not in piece["choices"][0]["delta"]["tool_calls"][0] for piece in pieces[1:])
    assert [piece["choices"][0]["finish_reason"] for piece in pieces] == [None] * (len(pieces) - 1) + ["tool_calls"]
    assert ["usage" in piece for piece in pieces] == [False] * (len(pieces) - 1) + [True]


def test_short_or_huge_tool_call_chunks_keep_a_bounded_count() -> None:
    """Short and mid-size calls stay one chunk; a huge one gets larger slices, not thousands of chunks."""
    short = {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]}}]}
    mid_call = {"index": 0, "function": {"name": "create_artifact", "arguments": "m" * pi_react._SLICE_ABOVE}}
    mid = {"choices": [{"index": 0, "delta": {"tool_calls": [mid_call]}}]}
    huge_call = {"index": 0, "id": "c1", "function": {"name": "create_artifact", "arguments": "x" * 1_000_000}}
    huge = {"choices": [{"index": 0, "delta": {"tool_calls": [huge_call]}}]}

    assert pi_react._sliced(short, {}) == [short]
    assert pi_react._sliced(mid, {}) == [mid]
    assert len(pi_react._sliced(huge, {})) == pi_react._MAX_SLICES
    assert _merge(pi_react._sliced(huge, {}))["tool_calls"][0]["function"]["arguments"] == "x" * 1_000_000


def test_only_long_artifact_calls_are_sliced_and_each_keeps_its_index() -> None:
    """A long call to another tool stays whole; a later artifact chunk uses the name seen earlier."""
    lookup = {"index": 0, "id": "c0", "function": {"name": "_lookup", "arguments": "y" * 5000}}
    other = {"choices": [{"index": 0, "delta": {"tool_calls": [lookup]}}]}
    artifact = {"id": "c1", "function": {"name": "create_artifact", "arguments": "a" * 2000}}
    both = {"choices": [{"index": 0, "delta": {"tool_calls": [lookup, artifact]}}]}
    later = {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 1, "function": {"arguments": "b" * 2000}}]}}]}

    pieces = pi_react._sliced(both, {})

    assert pi_react._sliced(other, {}) == [other]
    assert pieces[0]["choices"][0]["delta"]["tool_calls"] == [lookup]
    assert {part["index"] for piece in pieces[1:] for part in piece["choices"][0]["delta"]["tool_calls"]} == {1}
    assert len(pieces) >= 4
    assert [call["function"]["arguments"] for call in _merge(pieces)["tool_calls"]] == ["y" * 5000, "a" * 2000]
    assert len(pi_react._sliced(later, {1: "create_artifact"})) >= 3
    assert pi_react._sliced(later, {1: "_lookup"}) == [later]


async def test_slice_waits_stop_when_the_budget_of_a_model_call_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """Many long chunks in one model call add at most one budget of waits."""
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        """Record a wait without waiting.

        Args:
            seconds: The wait.
        """
        waits.append(seconds)

    monkeypatch.setattr(pi_react.asyncio, "sleep", fake_sleep)
    call = {"index": 0, "id": "c1", "function": {"name": "create_artifact", "arguments": "x" * 5000}}
    chunk_json = json.dumps({"choices": [{"index": 0, "delta": {"tool_calls": [call]}}]})
    budget = pi_react._PaceBudget()

    sent = [piece for _ in range(3) async for piece in pi_react._paced(chunk_json, {}, budget)]

    assert len(sent) == 3 * pi_react._MAX_SLICES
    assert waits == [pi_react._SLICE_GAP_SECONDS] * pi_react._MAX_SLICES


async def test_refused_submit_is_taken_back_and_the_turn_goes_on() -> None:
    """The guard's refusal is the submit's result; the streamed reply is reset; a later submit ends the turn."""
    refusals = iter(["Fill the run name first.", None])
    lm = _ScriptedLM([("submit", {_REPLY: "early"}), ("submit", {_REPLY: "ready"})])
    handlers, events = await _run(lm, program=_program(guard=lambda outputs: next(refusals)))

    assert handlers.reply == "ready"
    assert lm.requests[1]["messages"][-2] == {
        "role": "tool",
        "tool_call_id": lm.requests[1]["messages"][-3]["tool_calls"][0]["id"],
        "content": "Fill the run name first.",
    }
    kinds = [event["event"] for event in events if event["event"].startswith("message_")]
    assert kinds == ["message_patch", "message_reset", "message_patch"]


async def test_submit_beside_other_calls_is_refused() -> None:
    """A submit in the same step as another tool is not delivered, so the model reads the results first."""
    lm = _ScriptedLM([[("_lookup", {"name": "a"}), ("submit", {_REPLY: "guess"})], ("submit", {_REPLY: "real"})])
    handlers, _ = await _run(lm)

    assert handlers.reply == "real"
    tool_results = [message["content"] for message in lm.requests[1]["messages"] if message["role"] == "tool"]
    assert tool_results == ["value of a", pi_react._SUBMIT_NOT_ALONE]


async def test_every_call_carries_its_count_and_the_history_keeps_none() -> None:
    """Each call ends with its own count line; earlier count lines never reach a later prompt (SKY-1165)."""
    lm = _ScriptedLM([("_lookup", {"name": "a"}), ("_lookup", {"name": "b"}), ("submit", {_REPLY: "done"})])
    handlers, _ = await _run(lm)

    assert handlers.reply == "done"
    for number, request in enumerate(lm.requests, start=1):
        assert request["messages"][-1]["content"].endswith(_note(number, 6))
        assert json.dumps(request["messages"]).count("Model call ") == 1
    assert lm.requests[1]["messages"][-1] == {"role": "user", "content": _note(2, 6)}


async def test_budget_asks_for_submit_with_the_guard_off_then_stops() -> None:
    """The call after the budget asks for ``submit`` with auto tool choice; the guard is off; later calls stop."""
    program = _program(guard=lambda outputs: "never", max_iters=2)
    lm = _ScriptedLM([("_lookup", {"name": "a"}), ("_lookup", {"name": "b"}), ("submit", {_REPLY: "forced"})])
    handlers, _ = await _run(lm, program=program)

    assert handlers.reply == "forced"
    assert len(lm.requests) == 3
    assert all("tool_choice" not in request for request in lm.requests[:2])
    forced = lm.requests[2]
    assert forced["tool_choice"] == "auto"
    assert forced["parallel_tool_calls"] is False
    assert "reasoning_effort" not in forced
    assert forced["messages"][-1] == {"role": "user", "content": _note(3, 3, limit=True)}
    assert forced["messages"][-1]["content"].endswith(pi_react._STEP_LIMIT)
    assert program._forcing is False
    after = [json.loads(chunk) async for chunk in handlers.complete({"messages": []})]
    assert after == [json.loads(pi_react.stop_chunk())]
    assert len(lm.requests) == 3


def _coder_program(*, max_iters: int = 5) -> AgentProgram:
    """Build a program with two outputs, so a plain-text end gets a forced submit.

    Args:
        max_iters: The loop budget.

    Returns:
        The program.
    """
    signature = dspy.Signature("request: str -> summary: str, run_code: str", "Code.")
    return AgentProgram(signature, tools=[_lookup], max_iters=max_iters)


async def _run_coder(lm: dspy.BaseLM, monkeypatch: pytest.MonkeyPatch, *, max_iters: int = 5) -> dict[str, Any] | str:
    """Run the two-output program on the simulated Pi.

    Args:
        lm: The turn's LM.
        monkeypatch: Pytest's monkeypatch fixture.
        max_iters: The loop budget.

    Returns:
        The program's outputs, or the text reply.
    """
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    return await pi_react.run_react_program_on_pi(
        _coder_program(max_iters=max_iters), {"request": "write it"}, lm, input_field="request", binary="pi"
    )


async def test_forced_submit_with_cut_off_arguments_falls_back_to_the_text_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forced submit arguments that are not JSON leave the outputs unset, so the text reply stands."""
    lm = _ScriptedLM(["I wrote it.", ("submit", '{"summary": "Wro')])
    assert await _run_coder(lm, monkeypatch) == "I wrote it."
    assert len(lm.requests) == 2


async def test_forced_call_answered_in_plain_text_gives_the_text_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    """A forced call that still answers in plain text calls no submit; the first text reply stands."""
    lm = _ScriptedLM(["I wrote it.", "Here is the summary again."])
    assert await _run_coder(lm, monkeypatch) == "I wrote it."
    assert len(lm.requests) == 2


async def test_reply_without_submit_at_the_limit_ends_the_turn_in_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """A plain-text reply at the step limit ends the turn; the extra submit call gets its text, no error."""
    done = {"summary": "s", "run_code": "c"}
    lm = _ScriptedLM([("_lookup", {"name": "a"}), "Partial: found a.", ("submit", done)])
    assert await _run_coder(lm, monkeypatch, max_iters=1) == done
    assert len(lm.requests) == 3
    for request in lm.requests[1:]:
        assert request["tool_choice"] == "auto"
        assert request["messages"][-1] == {"role": "user", "content": _note(2, 2, limit=True)}
    assert lm.requests[2]["messages"][-2] == {"role": "assistant", "content": "Partial: found a."}


async def test_submit_beside_another_call_at_the_limit_is_kept_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """At the step limit only ``submit`` reaches Pi, so a submit beside another call ends the turn."""
    done = {"summary": "s", "run_code": "c"}
    lm = _ScriptedLM([("_lookup", {"name": "a"}), [("_lookup", {"name": "b"}), ("submit", done)]])
    assert await _run_coder(lm, monkeypatch, max_iters=1) == done
    assert len(lm.requests) == 2


async def test_other_call_at_the_limit_does_not_run_and_a_forced_submit_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-submit call at the step limit does not run; the silent turn gets one forced submit (SKY-1165)."""
    ran: list[str] = []

    def _probe(name: str) -> str:
        """Record a call.

        Args:
            name: The name to look up.

        Returns:
            A value.
        """
        ran.append(name)
        return f"value of {name}"

    program = _program(max_iters=1)
    program.tools["_lookup"].func = _probe
    lm = _ScriptedLM([("_lookup", {"name": "a"}), ("_lookup", {"name": "b"}), ("submit", {_REPLY: "Found a only."})])
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    reply = await pi_react.run_react_turn_on_pi(
        program,
        {"user_message": "hi"},
        cast(dspy.LM, lm),
        emit=lambda _event: None,
        output_field=_REPLY,
        input_field="user_message",
        binary="pi",
        pending_skip=frozenset(),
    )
    assert ran == ["a"]
    assert reply == "Found a only."
    assert len(lm.requests) == 3
    assert lm.requests[2]["tool_choice"] == "auto"
    assert lm.requests[2]["messages"][-1] == {"role": "user", "content": _note(2, 2, limit=True)}


class _ToolStreamingLM(_ScriptedLM):
    """A native LM that streams each text-and-calls step before it returns the whole reply."""

    def forward(self, prompt=None, messages=None, **kwargs):
        """Send the next step's text and calls to the active stream, then return the reply.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped response.
        """
        step = self._script[0]
        send = dspy.settings.send_stream
        if send is not None and isinstance(step, tuple) and isinstance(step[1], list):
            text, calls = step
            calls_delta = [
                {
                    "index": index,
                    "id": f"s{index}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for index, (name, args) in enumerate(calls)
            ]
            for delta in (Delta(content=text), Delta(tool_calls=calls_delta)):
                run_from_thread(send.send, ModelResponseStream(choices=[StreamingChoices(delta=delta)]))
        return super().forward(prompt=prompt, messages=messages, **kwargs)


@pytest.mark.parametrize("lm_class", [_ScriptedLM, _ToolStreamingLM], ids=["whole-reply", "streamed"])
@pytest.mark.parametrize(
    ("forced", "expected"),
    [(("submit", {_REPLY: "Found a only."}), "Found a only."), ("Still working.", "Let me look up b next.")],
    ids=["forced-submit-answers", "forced-submit-fails"],
)
async def test_plan_with_a_dropped_call_at_the_limit_gets_a_forced_submit(
    forced: tuple[str, dict[str, Any]] | str,
    expected: str,
    lm_class: type[_ScriptedLM],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A native reply at the limit with text and a non-submit call gets a forced submit; its text is the fallback.

    The streamed plan leaves the screen before the forced submit runs.
    """
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    lm = lm_class([("_lookup", {"name": "a"}), ("Let me look up b next.", [("_lookup", {"name": "b"})]), forced])
    events: list[dict[str, Any]] = []
    reply = await pi_react.run_react_turn_on_pi(
        _program(max_iters=1),
        {"user_message": "hi"},
        cast(dspy.LM, lm),
        emit=events.append,
        output_field=_REPLY,
        input_field="user_message",
        binary="pi",
        pending_skip=frozenset(),
    )
    assert reply == expected
    assert len(lm.requests) == 3
    assert [event["event"] for event in events][-2:] == ["message_patch", "message_reset"]


async def test_text_at_the_limit_gets_no_forced_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A one-output turn that ends in text at the step limit keeps that text and makes no extra call."""
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    lm = _ScriptedLM([("_lookup", {"name": "a"}), "Partial: found a."])
    reply = await pi_react.run_react_turn_on_pi(
        _program(max_iters=1),
        {"user_message": "hi"},
        cast(dspy.LM, lm),
        emit=lambda _event: None,
        output_field=_REPLY,
        input_field="user_message",
        binary="pi",
        pending_skip=frozenset(),
    )
    assert reply == "Partial: found a."
    assert len(lm.requests) == 2


async def test_streamed_other_call_at_the_limit_is_dropped() -> None:
    """The step-limit filter drops a streamed non-submit call and ends that chunk as plain text."""
    names = {0: "_lookup"}
    chunk = {
        "choices": [
            {
                "index": 0,
                "delta": {"content": "Partial.", "tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]},
                "finish_reason": "tool_calls",
            }
        ]
    }
    kept = json.loads(pi_react._submit_only(json.dumps(chunk), names))
    assert kept["choices"][0]["delta"] == {"content": "Partial."}
    assert kept["choices"][0]["finish_reason"] == "stop"
    names[1] = pi_react.SUBMIT_TOOL
    chunk["choices"][0]["delta"]["tool_calls"].append({"index": 1, "function": {"arguments": "{}"}})
    kept = json.loads(pi_react._submit_only(json.dumps(chunk), names))
    assert kept["choices"][0]["delta"]["tool_calls"] == [{"index": 1, "function": {"arguments": "{}"}}]
    assert kept["choices"][0]["finish_reason"] == "tool_calls"


def _bridge(handlers: ReactOnPi) -> tuple[_BridgeApp, httpx.AsyncClient]:
    """Serve the handlers on an in-process bridge.

    Args:
        handlers: The turn's handlers.

    Returns:
        The bridge and a client bound to it.
    """
    app = _BridgeApp(handlers, "turn-token")
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.app),
        base_url="http://bridge",
        headers={"authorization": "Bearer turn-token"},
    )
    return app, client


async def _close_during(handlers: ReactOnPi, tool: str, started: threading.Event) -> float:
    """Start a tool call on the bridge, then close the turn while the tool thread runs.

    Args:
        handlers: The turn's handlers.
        tool: The tool to call.
        started: Set by the tool when its thread starts.

    Returns:
        How long the close took, in seconds.
    """
    app, client = _bridge(handlers)
    request = asyncio.ensure_future(client.post("/call", json={"tool": tool, "args": {"name": "a"}}))
    assert await asyncio.to_thread(started.wait, 5)
    begin = time.monotonic()
    await app.close()
    took = time.monotonic() - begin
    request.cancel()
    await asyncio.gather(request, return_exceptions=True)
    await client.aclose()
    return took


async def test_a_stopped_turn_keeps_its_lock_until_the_tool_thread_ends() -> None:
    """Closing the turn signals the tool thread, and the lock stays held until the thread ends."""
    started, ended = threading.Event(), threading.Event()

    def wait_for_stop(name: str) -> str:
        """Block until the turn stops, then take a moment to end.

        Args:
            name: Ignored.

        Returns:
            A constant.
        """
        started.set()
        while not turn_stopped():
            time.sleep(0.01)
        time.sleep(0.2)
        ended.set()
        return "stopped"

    program = AgentProgram(dspy.Signature(f"user_message: str -> {_REPLY}: str"), tools=[wait_for_stop])
    handlers, _ = _handlers(_ScriptedLM([]), program=program)
    await _close_during(handlers, "wait_for_stop", started)
    assert ended.is_set()
    assert not handlers._lock.locked()


async def test_a_tool_thread_that_ignores_the_stop_holds_the_lock_only_for_a_bounded_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool thread that never checks the stop does not hold the turn open past the bound."""
    monkeypatch.setattr(pi_react, "_TOOL_STOP_WAIT_SECONDS", 0.2)
    started, release = threading.Event(), threading.Event()

    def stuck(name: str) -> str:
        """Block until the test releases it.

        Args:
            name: Ignored.

        Returns:
            A constant.
        """
        started.set()
        release.wait(10)
        return "late"

    program = AgentProgram(dspy.Signature(f"user_message: str -> {_REPLY}: str"), tools=[stuck])
    handlers, _ = _handlers(_ScriptedLM([]), program=program)
    try:
        took = await _close_during(handlers, "stuck", started)
    finally:
        release.set()
    assert 0.15 < took < 2
    assert not handlers._lock.locked()


def _text_stream(text: str) -> list[ModelResponseStream]:
    """Build a provider stream that answers in plain text and reports usage.

    Args:
        text: The reply.

    Returns:
        The stream chunks.
    """
    return [
        ModelResponseStream(id="r1", model="fake", choices=[StreamingChoices(index=0, delta=Delta(role="assistant", content=text))]),
        ModelResponseStream(id="r1", model="fake", choices=[StreamingChoices(index=0, delta=Delta(), finish_reason="stop")]),
        ModelResponseStream(
            id="r1", model="fake", choices=[], usage=Usage(prompt_tokens=5, completion_tokens=3, total_tokens=8)
        ),
    ]  # fmt: skip


async def test_plain_text_end_forces_one_metered_submit_that_fills_every_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A program with several outputs that ends in plain text gets one forced, metered submit with the guard off."""
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    requests: list[dict[str, Any]] = []
    forced_args = {"summary": "Wrote the scorer.", "run_code": "def run(): ...", "open_questions": ["Which split?"]}

    async def fake_acompletion(**request: Any) -> Any:
        """Answer the streamed call in plain text.

        Args:
            **request: The provider request.

        Returns:
            An async chunk iterator.
        """
        requests.append(request)

        async def stream() -> AsyncIterator[ModelResponseStream]:
            """Yield the text chunks.

            Yields:
                Stream chunks.
            """
            for chunk in _text_stream("I wrote it."):
                yield chunk

        return stream()

    def fake_completion(**request: Any) -> litellm.ModelResponse:
        """Answer the forced, unstreamed call with a submit.

        Args:
            **request: The provider request.

        Returns:
            The response.
        """
        requests.append(request)
        return _forced_response(forced_args)

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion", fake_completion)
    signature = dspy.Signature("request: str -> summary: str, run_code: str, open_questions: list[str]", "Code.")
    program = AgentProgram(signature, tools=[_lookup], max_iters=5, submit_guard=lambda outputs: "never")
    lm = MeteredLM(model="openai/gpt-4o-mini", cache=False)
    with dspy.context(track_usage=True):
        outputs = await pi_react.run_react_program_on_pi(
            program, {"request": "write it"}, lm, input_field="request", binary="pi"
        )

    assert outputs == forced_args
    assert len(requests) == 2
    forced = requests[1]
    assert forced["tool_choice"] == "auto"
    assert forced["parallel_tool_calls"] is False
    assert "reasoning_effort" not in forced
    assert forced["messages"][-2] == {"role": "assistant", "content": "I wrote it."}
    assert forced["messages"][-1] == {"role": "user", "content": f"{_note(2, 6)}\n\n{pi_react._SUBMIT_NOW}"}
    assert lm.usage_totals.calls == 2
    assert program._forcing is False


async def test_forced_submit_before_the_limit_has_the_true_call_number(monkeypatch: pytest.MonkeyPatch) -> None:
    """A forced submit before the step limit shows its own call number and does not say the limit is reached."""
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    args = {"summary": "Found a.", "run_code": "def run(): ...", "open_questions": []}
    lm = _ScriptedLM([("_lookup", {"name": "a"}), "I found a.", ("submit", args)])
    signature = "request: str -> summary: str, run_code: str, open_questions: list[str]"
    program = AgentProgram(signature, tools=[_lookup], max_iters=5)

    outputs = await pi_react.run_react_program_on_pi(
        program, {"request": "look"}, cast(dspy.LM, lm), input_field="request", binary="pi"
    )

    assert outputs == args
    assert len(lm.requests) == 3
    assert lm.requests[2]["messages"][-1] == {"role": "user", "content": f"{_note(3, 6)}\n\n{pi_react._SUBMIT_NOW}"}


def _forced_response(args: dict[str, Any]) -> litellm.ModelResponse:
    """Build a whole provider response that calls ``submit``.

    Args:
        args: The submit arguments.

    Returns:
        The response, with usage.
    """
    return litellm.ModelResponse(
        model="fake",
        choices=[{"index": 0, "finish_reason": "tool_calls", "message": _tool_message("submit", args, 99)}],
        usage={"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
    )


async def test_single_output_text_reply_ends_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """With one output, a plain-text final message is the reply; no forced submit follows."""
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    lm = _ScriptedLM(["Just text."])
    events: list[dict] = []
    reply = await pi_react.run_react_turn_on_pi(
        _program(),
        {"user_message": "hi"},
        lm,
        emit=events.append,
        output_field=_REPLY,
        input_field="user_message",
        binary="pi",
        pending_skip=frozenset(),
    )

    assert reply == "Just text."
    assert len(lm.requests) == 1
    assert [event["event"] for event in events] == ["tool_pending_clear", "message_patch"]


class _SteerStore:
    """An in-memory steer store holding one waiting message."""

    def __init__(self) -> None:
        """Queue one steer."""
        self.waiting = [("s1", "Use the cheaper model.")]
        self.delivered: list[tuple[str, str]] = []

    def take(self, owner: str, steer_key: str, *, max_chars: int | None = None) -> list[tuple[str, str]]:
        """Hand out the waiting steers.

        Args:
            owner: Ignored.
            steer_key: Ignored.
            max_chars: Ignored.

        Returns:
            The steers.
        """
        taken, self.waiting = self.waiting, []
        return taken

    def mark_delivered(self, owner: str, steer_key: str, taken: list[tuple[str, str]]) -> None:
        """Record delivery.

        Args:
            owner: Ignored.
            steer_key: Ignored.
            taken: The delivered steers.
        """
        self.delivered += taken

    def return_unread(self, owner: str, steer_key: str, taken: list[tuple[str, str]]) -> None:
        """Not expected.

        Args:
            owner: Ignored.
            steer_key: Ignored.
            taken: Ignored.
        """
        raise AssertionError("delivery should succeed")


async def test_steer_joins_the_prompt_from_the_second_call() -> None:
    """A waiting steer is not read before the first step; it joins as a user message before the next call."""
    store = _SteerStore()
    events: list[dict] = []
    inbox = SteerInbox(owner="u", steer_key="k", input_field="user_message", emit=events.append, store=cast(Any, store))
    lm = _ScriptedLM([("_lookup", {"name": "a"}), ("submit", {_REPLY: "ok"}), ("submit", {_REPLY: "unused"})])
    handlers, _ = await _run(lm, inbox=inbox)

    assert handlers.reply == "ok"
    assert len(lm.requests[0]["messages"]) == 2
    second = lm.requests[1]["messages"]
    assert [message["role"] for message in second[2:]] == ["assistant", "tool", "user"]
    assert second[-1]["content"] == f"[[ ## user_message ## ]]\nUse the cheaper model.\n\n{_note(2, 6)}"
    assert store.delivered == [("s1", "Use the cheaper model.")]
    assert events == [{"event": STEER_APPLIED_EVENT, "data": {"ids": ["s1"], "text": "Use the cheaper model."}}]


async def test_steer_hook_runs_before_the_steer_reaches_the_prompt() -> None:
    """The inbox hook gets the steer text before the next model call; a failing hook still delivers the steer."""
    lm = _ScriptedLM([("_lookup", {"name": "a"}), ("submit", {_REPLY: "ok"}), ("submit", {_REPLY: "unused"})])
    calls: list[tuple[str, int]] = []

    def on_taken(text: str) -> None:
        """Record the text and how many model calls ran so far, then fail.

        Args:
            text: The steered text.

        Raises:
            RuntimeError: Always, to check that a hook failure does not drop the steer.
        """
        calls.append((text, len(lm.requests)))
        raise RuntimeError("store down")

    inbox = SteerInbox(
        owner="u",
        steer_key="k",
        input_field="user_message",
        emit=lambda event: None,
        store=cast(Any, _SteerStore()),
        on_taken=on_taken,
    )
    handlers, _ = await _run(lm, inbox=inbox)

    assert handlers.reply == "ok"
    assert calls == [("Use the cheaper model.", 1)]
    assert lm.requests[1]["messages"][-1]["content"].startswith("[[ ## user_message ## ]]\nUse the cheaper model.")


def _stream_chunks(tool: str, args: dict[str, Any]) -> list[ModelResponseStream]:
    """Build a provider stream that calls one tool and reports usage.

    Args:
        tool: The tool name.
        args: Its arguments.

    Returns:
        The stream chunks.
    """
    call = {"index": 0, "id": "c1", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}
    return [
        ModelResponseStream(
            id="r1", model="fake", choices=[StreamingChoices(index=0, delta=Delta(role="assistant", tool_calls=[call]))]
        ),
        ModelResponseStream(id="r1", model="fake", choices=[StreamingChoices(index=0, delta=Delta(), finish_reason="tool_calls")]),
        ModelResponseStream(
            id="r1", model="fake", choices=[], usage=Usage(prompt_tokens=11, completion_tokens=7, total_tokens=18)
        ),
    ]  # fmt: skip


@pytest.mark.parametrize(
    "model",
    ["openai/gpt-4o-mini", "openai/glm-5.3-flash-uncensored", "litellm_proxy/z-ai/glm-4.6"],
    ids=["known", "byok-custom", "managed-openrouter"],
)
async def test_relay_streams_through_the_metered_lm(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    """Each relayed call goes through the turn's MeteredLM with native tools: chunks reach Pi, usage is counted.

    A custom BYOK model and a managed OpenRouter model meter the same way as a
    model LiteLLM knows (SKY-1330).
    """
    requests: list[dict[str, Any]] = []
    script = [_stream_chunks("_lookup", {"name": "a"}), _stream_chunks("submit", {_REPLY: "metered"})]

    async def fake_acompletion(**request: Any) -> AsyncIterator[ModelResponseStream]:
        """Stream the next scripted response.

        Args:
            **request: The provider request.

        Returns:
            An async chunk iterator.
        """
        requests.append(request)
        chunks = script.pop(0)

        async def stream() -> AsyncIterator[ModelResponseStream]:
            """Yield the chunks.

            Yields:
                Stream chunks.
            """
            for chunk in chunks:
                yield chunk

        return stream()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    lm = MeteredLM(model=model, cache=False)
    with dspy.context(track_usage=True):
        handlers, events = await _run(lm)

    assert handlers.reply == "metered"
    assert len(requests) == 2
    assert all(request["stream"] for request in requests)
    assert all({tool["function"]["name"] for tool in request["tools"]} >= {"_lookup", "submit"} for request in requests)
    assert requests[1]["messages"][-2]["content"] == "value of a"
    assert lm.usage_totals.calls == 2
    assert lm.usage_totals.input_tokens == 22
    assert lm.usage_totals.output_tokens == 14
    assert [event for event in events if event["event"] == "message_patch"] == [
        {"event": "message_patch", "data": {"chunk": "metered"}}
    ]


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (["half \ud83d x"], "half ? x"),
        (["ok \ud83d", "\ude00 end"], "ok 😀 end"),
        (["שלום 😀", " end"], "שלום 😀 end"),
    ],
    ids=["alone", "split", "whole"],
)
@pytest.mark.parametrize("field", ["content", "reasoning_content", "arguments", "escaped"])
@pytest.mark.parametrize("real", [False, pytest.param(True, marks=_needs_pi)], ids=["in-process", "real-pi"])
async def test_a_cut_character_in_the_stream_ends_no_turn(
    monkeypatch: pytest.MonkeyPatch, real: bool, field: str, parts: list[str], expected: str
) -> None:
    """Half a character in any part of the stream leaves the turn alive, and a cut emoji is whole again (SM-i-1).

    Args:
        monkeypatch: Replaces LiteLLM's call.
        real: Whether the pinned Pi runs the turn, through the real bridge.
        field: Where the text is; ``escaped`` is a submit call whose JSON holds ASCII escapes.
        parts: The text of each chunk.
        expected: The text that the reader gets.
    """
    requests: list[dict[str, Any]] = []
    in_submit = field in ("arguments", "escaped")

    def delta(index: int, part: str) -> Delta:
        """Build the chunk of one part.

        Args:
            index: The part's position.
            part: The text.

        Returns:
            The delta.
        """
        if not in_submit:
            texts: dict[str, Any] = {field: part}
            return Delta(**texts)
        text = json.dumps(part)[1:-1] if field == "escaped" else part
        start = f'{{"{_REPLY}": "' if index == 0 else ""
        end = '"}' if index == len(parts) - 1 else ""
        call = {"index": 0, "type": "function", "function": {"arguments": start + text + end}}
        if index == 0:
            call["id"] = "c1"
            call["function"]["name"] = "submit"
        return Delta(tool_calls=[call])

    def chunk(delta: Delta, finish: str | None = None) -> ModelResponseStream:
        """Build one chunk.

        Args:
            delta: Its delta.
            finish: Its finish reason.

        Returns:
            The chunk.
        """
        return ModelResponseStream(
            id="r1", model="fake", choices=[StreamingChoices(index=0, delta=delta, finish_reason=finish)]
        )

    cut = [chunk(delta(index, part)) for index, part in enumerate(parts)]
    script = [[*cut, chunk(Delta(), "tool_calls")], _stream_chunks("submit", {_REPLY: "FINAL"})]
    if not in_submit:
        script[0][-1:] = _stream_chunks("_lookup", {"name": "a" if "😀" in parts[0] else "a \ud83d"})

    async def fake_acompletion(**request: Any) -> AsyncIterator[ModelResponseStream]:
        """Stream the next scripted response.

        Args:
            **request: The provider request.

        Returns:
            An async chunk iterator.
        """
        requests.append(request)

        async def stream() -> AsyncIterator[ModelResponseStream]:
            """Yield the chunks."""
            for item in script.pop(0):
                yield item

        return stream()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    if field == "escaped" and expected == "half ? x" and not real:
        pytest.skip("the bridge repairs the arguments, and the in-process stand-in has none")
    handlers, events = _handlers(MeteredLM(model="openai/gpt-4o-mini", cache=False))
    run = run_pi_turn if real else _simulated_pi
    await run(binary=str(_REAL_PI), handlers=handlers, translator=handlers._translator, prompt="hi")
    assert handlers.reply == (expected if in_submit else "FINAL")
    json.dumps([request["messages"] for request in requests], ensure_ascii=False).encode()
    json.dumps(events, ensure_ascii=False).encode()
    thinking = [event["data"]["chunk"] for event in events if event["event"] == "reasoning_patch"]
    if real and field == "reasoning_content":
        assert expected in "".join(thinking)


async def test_lm_failure_reaches_the_bridge_as_itself() -> None:
    """A provider or budget error from the LM propagates out of the relay unchanged."""

    class _Broken(_ScriptedLM):
        """An LM whose calls fail."""

        def forward(self, prompt=None, messages=None, **kwargs):
            """Fail.

            Args:
                prompt: Unused.
                messages: Unused.
                **kwargs: Unused.

            Raises:
                PermissionError: Always.
            """
            raise PermissionError("budget reached")

    handlers, _ = _handlers(_Broken([]))
    with pytest.raises(PermissionError, match="budget reached"):
        async for _ in handlers.complete({"messages": [{"role": "user", "content": "hi"}]}):
            pass


# --- The setup agent's tools through the bridge ---------------------------------------------

# A question, so a screen turn's guard lets the reply end the turn.
_SETUP_REPLY = "All set. Shall we go on?"
_READY: dict[str, Any] = {
    "job_name": "My run",
    "task_objective": "Answer support questions",
    "repository": "acme/bot",
    "data_mode": "pairs",
    "dataset_ready": True,
    "staged_dataset_id": "ds_1",
}


class _Spec:
    """A minimal MCP tool listing entry."""

    def __init__(self, name: str) -> None:
        """Name the tool.

        Args:
            name: The tool's MCP name.
        """
        self.name = name
        self.description = "test tool"
        self.inputSchema = {"type": "object", "properties": {}}


class _Session:
    """An MCP session that lists the given tools."""

    def __init__(self, names: list[str]) -> None:
        """Remember the names.

        Args:
            names: The listed tool names.
        """
        self.tools = [_Spec(name) for name in names]

    async def list_tools(self) -> _Session:
        """List the tools."""
        return self


def _recording_mcp_tool(session: _Session, spec: _Spec) -> dspy.Tool:
    """Build an MCP tool stand-in that answers with its own name.

    Args:
        session: Ignored.
        spec: The listed tool.

    Returns:
        The tool.
    """

    async def func(**kwargs: Any) -> dict[str, Any]:
        """Answer the call.

        Args:
            **kwargs: The call's arguments.

        Returns:
            A result naming the tool.
        """
        return {"called": spec.name}

    return dspy.Tool(func=func, name=spec.name, desc="test tool", args={}, arg_types={}, arg_desc={})


async def _setup_turn(
    monkeypatch: pytest.MonkeyPatch, state: dict[str, Any], tool: str, args: dict[str, Any]
) -> tuple[str, list[dict], _ScriptedLM]:
    """Run one setup-agent turn on the Pi path that calls ``tool`` and then submits.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        state: The wizard snapshot.
        tool: The tool the model calls.
        args: Its arguments.

    Returns:
        The reply, the stream events and the LM.
    """
    names = sorted(screen_tools(tools_for(cast(WizardState, state)), cast(WizardState, state)))

    @asynccontextmanager
    async def session(mcp_url: str, *, auth_header: str | None = None) -> AsyncIterator[_Session]:
        """Yield the fake session.

        Args:
            mcp_url: Ignored.
            auth_header: Ignored.
        """
        yield _Session(names)

    monkeypatch.setattr(generalist_module, "_mcp_session", session)
    monkeypatch.setattr(dspy.Tool, "from_mcp_tool", staticmethod(_recording_mcp_tool))
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    lm = _ScriptedLM([(tool, args), ("submit", {_REPLY: _SETUP_REPLY})])
    events: list[dict] = []
    registry = ApprovalRegistry()
    loop = asyncio.get_running_loop()

    def emit(event: dict) -> None:
        """Record the event and approve any approval request, as the user would.

        Args:
            event: One stream event.
        """
        events.append(event)
        if event["event"] == "pending_approval":
            loop.call_soon_threadsafe(registry.resolve, event["data"]["id"], True)

    reply = await generalist_module._drive_generalist_agent(
        mcp_url="http://unused/mcp/",
        wizard_state=cast(WizardState, state),
        chat_history=[],
        user_message="go",
        trust_mode="full_access",
        registry=registry,
        emit=emit,
        lm=lm,
        reply_language="English",
        command_variables=True,
    )
    return reply, events, lm


def _mcp_roster() -> list[str]:
    """List the MCP tools the setup agent offers on a ready setup.

    Returns:
        The tool names.
    """
    tools = screen_tools(tools_for(cast(WizardState, _READY)), cast(WizardState, _READY))
    # A turn with no stored chat gets no artifact tool (SKY-1047), and ``_setup_turn`` stores none.
    return sorted(tools - generalist_module._ARTIFACT_TOOLS)


@pytest.mark.parametrize("tool", _mcp_roster())
async def test_each_mcp_tool_runs_through_the_bridge(monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """Every MCP tool the agent sees runs through the bridge with its usual events; a confirmation still asks."""
    reply, events, lm = await _setup_turn(monkeypatch, _READY, tool, {})

    assert reply == _SETUP_REPLY
    assert tool in {spec["function"]["name"] for spec in lm.requests[0]["tools"]}
    starts = [event["data"]["tool"] for event in events if event["event"] == "tool_start"]
    ends = [(event["data"]["tool"], event["data"]["status"]) for event in events if event["event"] == "tool_end"]
    assert starts == [tool]
    assert ends == [(tool, "ok")]
    assert [event["data"] for event in events if event["event"] == "tool_pending"] == [{"index": 0, "tool": tool}]
    # The samples listing adds a language note around the result, as on the DSPy loop.
    assert json.dumps({"called": tool}) in lm.requests[1]["messages"][-2]["content"]


def _nav_roster() -> list[str]:
    """List the screen agent's own navigation tools.

    Returns:
        The tool names.
    """
    state = cast(WizardState, {**_READY, "wizard_screen": "brief"})
    return sorted(tool.name for tool in screen_nav_tools(state, generalist_module._TurnAuthoringFlag()))


@pytest.mark.parametrize("tool", _nav_roster())
async def test_each_screen_tool_runs_through_the_bridge(monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """The screen agent's navigation tools run through the bridge and report back as before."""
    state = {**_READY, "wizard_screen": "budget"}
    args = {
        "go_back_to_screen": {"screen_id": "brief", "request": "Change the goal"},
        "ask_user": {
            "questions_json": json.dumps(
                [{"question": "Which model?", "header": "Model", "options": [{"label": "A"}, {"label": "B"}]}]
            )
        },
    }.get(tool, {"note": "cheap"})
    reply, events, lm = await _setup_turn(monkeypatch, state, tool, args)

    assert reply == _SETUP_REPLY
    ends = [event["data"] for event in events if event["event"] == "tool_end"]
    assert [end["tool"] for end in ends] == [tool]
    assert lm.requests[1]["messages"][-2]["role"] == "tool"


async def test_todo_tool_runs_through_the_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    """``TodoWrite`` streams the whole list, as on the DSPy loop."""
    todos = [{"content": "Fill the name", "status": "in_progress"}]
    reply, events, _ = await _setup_turn(monkeypatch, {}, "TodoWrite", {"todos": todos, "intro": "I fill it."})

    assert reply == _SETUP_REPLY
    steps = [{"step": "Fill the name", "status": "in_progress"}]
    data = {"explanation": "I fill it.", "steps": steps, "status": "active"}
    assert {"event": "todo_update", "data": data} in events


async def test_setup_turn_without_an_answer_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Pi turn that ends with no reply raises, so the chat shows an error and not a blank message."""

    @asynccontextmanager
    async def session(mcp_url: str, *, auth_header: str | None = None) -> AsyncIterator[_Session]:
        """Yield an empty fake session.

        Args:
            mcp_url: Ignored.
            auth_header: Ignored.
        """
        yield _Session([])

    monkeypatch.setattr(generalist_module, "_mcp_session", session)
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    with pytest.raises(AgentStoppedError, match="stopped before it answered"):
        await generalist_module._drive_generalist_agent(
            mcp_url="http://unused/mcp/",
            wizard_state=WizardState(),
            chat_history=[],
            user_message="go",
            trust_mode="full_access",
            registry=ApprovalRegistry(),
            emit=lambda event: None,
            lm=_ScriptedLM(["", ""]),
            reply_language="English",
            command_variables=True,
        )


class _UnknownModelLM(_ScriptedLM):
    """A scripted LM that LiteLLM's capability map does not know, like a custom BYOK model."""

    @property
    def supports_function_calling(self) -> bool:
        """Report no known native tool-call support."""
        return False


async def test_model_unknown_to_litellm_still_gets_native_tools() -> None:
    """Every model gets the tools as native definitions; the DSPy text protocol is never asked for (SKY-1330)."""
    lm = _UnknownModelLM([("_lookup", {"name": "a"})])
    handlers, _ = _handlers(lm)

    chunks = [json.loads(chunk) async for chunk in handlers.complete({"messages": [], "tools": []})]

    assert _merge(chunks)["tool_calls"][0]["function"]["name"] == "_lookup"
    assert {tool["function"]["name"] for tool in lm.requests[0]["tools"]} >= {"_lookup", "submit"}
    assert lm.requests[0]["parallel_tool_calls"] is False
    assert "[[ ## tool_calls ## ]]" not in json.dumps(lm.requests[0]["messages"])


@pytest.mark.parametrize("model", ["ollama_chat/qwen3", "zai/glm-4.6"])
async def test_route_without_parallel_tool_calls_does_not_get_the_field(model: str) -> None:
    """LiteLLM refuses ``parallel_tool_calls`` for some routes, so the relay leaves it out there (SKY-1330).

    Args:
        model: A LiteLLM route whose parameters do not list the field.
    """
    lm = _UnknownModelLM([("_lookup", {"name": "a"})])
    lm.model = model
    handlers, _ = _handlers(lm)

    chunks = [json.loads(chunk) async for chunk in handlers.complete({"messages": [], "tools": []})]

    assert _merge(chunks)["tool_calls"][0]["function"]["name"] == "_lookup"
    assert {tool["function"]["name"] for tool in lm.requests[0]["tools"]} >= {"_lookup", "submit"}
    assert "parallel_tool_calls" not in lm.requests[0]


async def test_model_with_no_provider_prefix_prints_no_litellm_banner(capsys: pytest.CaptureFixture[str]) -> None:
    """A custom BYOK model id with no provider prefix builds the relay without LiteLLM's stdout banner (SKY-1330).

    Args:
        capsys: Captures what the relay prints.
    """
    lm = _UnknownModelLM([("_lookup", {"name": "a"})])
    lm.model = "glm-4.5-flash"
    handlers, _ = _handlers(lm)

    chunks = [json.loads(chunk) async for chunk in handlers.complete({"messages": [], "tools": []})]

    assert _merge(chunks)["tool_calls"][0]["function"]["name"] == "_lookup"
    assert "parallel_tool_calls" not in lm.requests[0]
    assert "Provider List" not in capsys.readouterr().out


class _RefusesToolsLM(_ScriptedLM):
    """An LM whose host answers 400 to a request with tools."""

    def forward(self, prompt=None, messages=None, **kwargs):
        """Refuse the tools.

        Args:
            prompt: Unused.
            messages: Unused.
            **kwargs: Unused.

        Raises:
            litellm.BadRequestError: Always.
        """
        raise litellm.BadRequestError("tools is not supported for this model", model="byok", llm_provider="openai")


async def test_host_that_refuses_tools_raises_its_own_message() -> None:
    """A host without tool support ends the turn with a tools error that keeps the host's words."""
    handlers, _ = _handlers(_RefusesToolsLM([]))

    with pytest.raises(ModelToolsUnsupportedError, match="tools is not supported for this model"):
        async for _ in handlers.complete({"messages": [], "tools": []}):
            pass


@pytest.mark.parametrize(
    ("message", "refused"),
    [
        ("tools is not supported for this model", True),
        ("This model does not support tools", True),
        ("No endpoints found that support tool use", True),
        ("tool_choice is unavailable for this endpoint", True),
        ("Unknown parameter: 'tools'", True),
        ('"auto" tool choice requires --enable-auto-tool-choice and --tool-call-parser to be set', True),
        ("Function calling is not enabled for this model", True),
        ("Unrecognized request argument supplied: tools", True),
        ("Unrecognized request argument supplied: parallel_tool_calls", False),
        ("tools.0.function.parameters: invalid JSON schema", True),
        ("messages with role 'tool' must be a response to a preceding message with 'tool_calls'", False),
        ("Invalid tool_call_id: c1", False),
        (
            "messages.2.content.0: unexpected `tool_use_id` found in `tool_result` blocks: c1. Each `tool_result`"
            " block must have a corresponding `tool_use` block in the previous message.",
            False,
        ),
        ("Please ensure that function response turn comes immediately after a function call turn.", False),
        (
            "Please ensure that the number of function response parts is equal to the number of function call"
            " parts of the function call turn.",
            False,
        ),
        ("messages.1.content.1: `tool_use` ids must be unique", False),
        ("thinking is enabled but reasoning_content is missing in assistant tool call message at index 2", False),
        ("property 'reasoning_content' is unsupported, did you mean 'reasoning'?", False),
        ("Extra inputs are not permitted: messages.1.tool_calls reasoning_details", False),
        ("temperature out of range", False),
    ],
)
def test_only_a_tools_refusal_is_called_one(message: str, refused: bool) -> None:
    """A host that refuses tools is named; a bad request about one tool message is not."""
    error = litellm.BadRequestError(message, model="byok", llm_provider="openai")

    assert pi_react._tools_refused(error) is refused


class _RefusesParallelLM(_ScriptedLM):
    """An OpenAI-compatible BYOK host that answers 400 to ``parallel_tool_calls``."""

    def forward(self, prompt=None, messages=None, **kwargs):
        """Refuse a request with the field, and answer one without it.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            The next scripted message.

        Raises:
            litellm.BadRequestError: When the request has ``parallel_tool_calls``.
        """
        if "parallel_tool_calls" in kwargs:
            self.requests.append({"messages": messages, **kwargs})
            raise litellm.BadRequestError(
                "Unrecognized request argument supplied: parallel_tool_calls", model="byok", llm_provider="openai"
            )
        return super().forward(prompt=prompt, messages=messages, **kwargs)


async def test_host_that_refuses_parallel_tool_calls_gets_one_retry_without_it() -> None:
    """A host that rejects ``parallel_tool_calls`` still runs tools; the turn is not called tool-less (SKY-1330)."""
    lm = _RefusesParallelLM([("_lookup", {"name": "a"}), ("_lookup", {"name": "b"})])
    handlers, _ = _handlers(lm)

    first = [json.loads(chunk) async for chunk in handlers.complete({"messages": [], "tools": []})]
    second = [json.loads(chunk) async for chunk in handlers.complete({"messages": [], "tools": []})]

    assert _merge(first)["tool_calls"][0]["function"]["name"] == "_lookup"
    assert _merge(second)["tool_calls"][0]["function"]["name"] == "_lookup"
    assert [("parallel_tool_calls" in request) for request in lm.requests] == [True, False, False]


async def test_other_bad_request_is_not_called_a_tool_refusal() -> None:
    """A bad request that does not name tools keeps its own error."""

    class _BadRequest(_ScriptedLM):
        """An LM whose host answers 400 for another reason."""

        def forward(self, prompt=None, messages=None, **kwargs):
            """Fail with a bad request.

            Args:
                prompt: Unused.
                messages: Unused.
                **kwargs: Unused.

            Raises:
                litellm.BadRequestError: Always.
            """
            raise litellm.BadRequestError("temperature out of range", model="byok", llm_provider="openai")

    handlers, _ = _handlers(_BadRequest([]))

    with pytest.raises(litellm.BadRequestError, match="temperature"):
        async for _ in handlers.complete({"messages": [], "tools": []}):
            pass


async def _program_turn(
    lm: dspy.BaseLM, monkeypatch: pytest.MonkeyPatch, *, max_iters: int = 5, todo: TodoState | None = None
) -> ReactOnPi:
    """Run one simulated turn through ``_run_program``, forced submit included.

    Args:
        lm: The turn's LM.
        monkeypatch: Replaces Pi with the simulation.
        max_iters: The loop budget.
        todo: The turn's to-do list, or ``None``.

    Returns:
        The handlers after the turn.
    """
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    handlers, _ = await pi_react._run_program(
        _program(max_iters=max_iters),
        {"user_message": "hi"},
        cast(dspy.LM, lm),
        emit=lambda event: None,
        output_field=_REPLY,
        input_field="user_message",
        binary="pi",
        pending_skip=frozenset(),
        steer_inbox=None,
        todo=todo,
    )
    return handlers


@pytest.mark.parametrize(("max_iters", "reminded"), [(5, True), (1, False)])
async def test_a_forced_submit_gets_no_to_do_reminder(
    monkeypatch: pytest.MonkeyPatch, max_iters: int, reminded: bool
) -> None:
    """The model can only submit in a forced call, so a reminder that is due then does not go out.

    Args:
        monkeypatch: Replaces Pi with the simulation.
        max_iters: The loop budget; with 1 the second call is the forced one.
        reminded: Whether the second call has the reminder.
    """
    lm = _ScriptedLM([("_lookup", {"name": "a"}), ("submit", {_REPLY: "ok"})])
    todo = TodoState(None, {"write": 9, "reminder": 9})

    await _program_turn(lm, monkeypatch, max_iters=max_iters, todo=todo)

    assert len(lm.requests) == 2
    assert ("Reminder from the app" in json.dumps(lm.requests[1]["messages"])) == reminded


async def test_the_to_do_tool_lets_the_model_call_tools_in_parallel() -> None:
    """A list call goes in the same reply as other work, so the request does not ask for single calls."""
    lm = _ScriptedLM([("_lookup", {"name": "a"})])
    tools = [_lookup, todo_tool(lambda event: None, TodoState())]
    program = AgentProgram(f"user_message: str -> {_REPLY}: str", tools=tools, max_iters=5)
    handlers, _ = _handlers(lm, program=program)

    _ = [chunk async for chunk in handlers.complete({"messages": [], "tools": []})]

    assert "parallel_tool_calls" not in lm.requests[0]
    assert {spec["function"]["name"] for spec in lm.requests[0]["tools"]} >= {TODO_WRITE_TOOL}


async def test_empty_reply_before_the_limit_gets_a_forced_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A step that ends after thinking only, with no text and no call, still gives the turn a reply (SKY-1330)."""
    lm = _ScriptedLM([("_lookup", {"name": "a"}), "", ("submit", {_REPLY: "forced"})])

    handlers = await _program_turn(lm, monkeypatch)

    assert handlers.reply == "forced"
    assert len(lm.requests) == 3
    assert lm.requests[2]["tool_choice"] == "auto"


async def test_a_forced_submit_gives_a_reply_without_half_a_character(monkeypatch: pytest.MonkeyPatch) -> None:
    """The forced call does not go through Pi's bridge, so the turn repairs its arguments itself (SM-i-1)."""
    # The arguments hold the halves as ASCII escapes, so only the parsed value shows them.
    lm = _ScriptedLM(["", ("submit", json.dumps({_REPLY: "שלום \ud83d\ude00 half \ud83d x"}))])

    handlers = await _program_turn(lm, monkeypatch)

    assert len(lm.requests) == 2
    assert ascii(handlers.reply) == ascii("שלום 😀 half ? x")


async def test_thinking_only_reply_before_the_limit_gets_a_forced_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    """An inline ``<think>`` block is thinking, not a reply, so the turn still gets a forced submit (SKY-1330)."""
    lm = _ScriptedLM([("_lookup", {"name": "a"}), "<think>I am done.</think>", ("submit", {_REPLY: "forced"})])

    handlers = await _program_turn(lm, monkeypatch)

    assert handlers.reply == "forced"
    assert len(lm.requests) == 3


async def test_forced_submit_without_submit_leaves_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A forced submit that still calls nothing leaves no reply, so the turn fails with AgentStoppedError."""
    lm = _ScriptedLM([("_lookup", {"name": "a"}), "", ""])

    handlers = await _program_turn(lm, monkeypatch)

    assert handlers.reply is None
    assert not handlers._translator.text_reply.strip()
    with pytest.raises(AgentStoppedError):
        _require_answer(None, handlers._translator.text_reply)


def test_tool_calling_lm_copy_does_not_recurse() -> None:
    """A copy reads attributes before ``_lm`` exists, which must fail cleanly, not recurse."""
    wrapped = copy.copy(pi_react._ToolCallingLM(_ScriptedLM([])))

    assert wrapped.supports_function_calling is True
    assert wrapped.model == "openai/scripted"


async def test_text_reply_before_the_limit_gets_no_forced_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A plain-text final message is the reply of a one-output program; no extra call is made."""
    lm = _ScriptedLM(["Here is the answer."])

    handlers = await _program_turn(lm, monkeypatch)

    assert handlers.outputs is None
    assert handlers._translator.text_reply == "Here is the answer."
    assert len(lm.requests) == 1


# Backticked words in the setup prompts that name a field, a screen, an engine or a value, not a tool.
_NOT_TOOLS = frozenset(
    {
        "artifact",
        "ascent_toml",
        "assistant_message",
        "auto",
        "autoresearch",
        "best_of_n",
        "brief",
        "budget",
        "cases",
        "changed_repository_files",
        "check",
        "clear",
        "column_mapping",
        "command",
        "compose",
        "continue_blocked_by",
        "data_mode",
        "dataset_columns",
        "dataset_spec",
        "dataset_warning",
        "description",
        "direction",
        "dockerfile",
        "editable",
        "entry",
        "expected",
        "expected_field",
        "exploits",
        "feedback",
        "files",
        "fractions",
        "full_name",
        "gepa",
        "github",
        "github_connected",
        "gitlab",
        "headers",
        "href",
        "illegal",
        "image",
        "input",
        "input_fields",
        "is_private",
        "job_description",
        "job_name",
        "locale",
        "look",
        "manual",
        "mcp",
        "metric",
        "metric_code",
        "mode",
        "model_config",
        "model_name",
        "models",
        "name",
        "needs_dataset_spec",
        "network",
        "notes_from_earlier_screens",
        "ok",
        "objective",
        "only",
        "optimizer_choice",
        "output",
        "overview",
        "page_only",
        "pairs",
        "patch",
        "path",
        "plan",
        "preview",
        "problems",
        "prompt",
        "protected",
        "provider",
        "query",
        "reference",
        "reflection_model_config",
        "reply_language",
        "repo_branch",
        "repo_check",
        "repo_provider",
        "repository",
        "require",
        "row_count",
        "run_cli",
        "run_code",
        "saved",
        "score",
        "scores",
        "screen_nav",
        "services",
        "setup",
        "shinka_evolve",
        "single",
        "skipped",
        "source",
        "spending_floor_cents",
        "spending_limit_usd",
        "split",
        "split_fractions",
        "staged_dataset_id",
        "tab",
        "target",
        "task",
        "task_background",
        "task_objective",
        "timeout",
        "to",
        "tools",
        "unchecked",
        "url",
        "user_message",
        "vcpus",
        "wizard_code_assist",
        "wizard_screen",
        "wizard_split_mode",
        "wizard_state",
    }
)


@pytest.mark.parametrize("screen", [*generalist_module._SCREEN_ORDER, None])
async def test_setup_prompt_names_only_tools_of_the_turn(monkeypatch: pytest.MonkeyPatch, screen: str | None) -> None:
    """Every backticked tool name in a setup prompt is a tool the turn offers (SKY-745).

    A short name such as ``clone_job`` counts when a tool of the turn starts with it.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        screen: The wizard screen, or ``None`` for the chat with no screen.
    """
    state = _READY if screen is None else {**_READY, "wizard_screen": screen}
    _, _, lm = await _setup_turn(
        monkeypatch, state, "TodoWrite", {"todos": [{"content": "Look", "status": "in_progress"}]}
    )
    prompt = lm.requests[0]["messages"][0]["content"]
    tools = {spec["function"]["name"] for spec in lm.requests[0]["tools"]}

    unknown = {
        name
        for name in re.findall(r"``([a-z_][a-z0-9_]*)``", prompt)
        if name not in tools and name not in _NOT_TOOLS and not any(tool.startswith(f"{name}_") for tool in tools)
    }

    assert not unknown
    assert _NOT_TOOLS.isdisjoint(generalist_module._TURN_TOOL_RULES | tools)


async def test_model_waits_leave_the_shared_threads_free() -> None:
    """Many subagents that wait for their models do not block the API routes of other users."""
    both_wait = threading.Barrier(3, timeout=5)

    def lm(**_: Any) -> list[str]:
        """Answer after both calls and the route thread run at the same time."""
        both_wait.wait()
        return ["ok"]

    async def ask() -> list[Any]:
        """Make one streamed call."""
        result: list[Any] = []
        async for _ in ReactOnPi._streamed_call(cast(Any, SimpleNamespace(_lm=lm)), [], {}, result):
            pass
        return result

    shared = anyio.to_thread.current_default_thread_limiter()
    before, shared.total_tokens = shared.total_tokens, 1
    try:
        answers = await asyncio.gather(ask(), ask(), anyio.to_thread.run_sync(both_wait.wait))
    finally:
        shared.total_tokens = before
    assert answers[:2] == [[["ok"]], [["ok"]]]
