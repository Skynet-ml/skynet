"""Run one turn of an :class:`AgentProgram` on the Pi harness (SKY-327).

Pi owns the loop; this module keeps the program's contract:

* **Prompt.** The relay renders the program's own prompt with
  :class:`AppendOnlyChatAdapter` (system message, replayed history, the
  turn's input fields) and sends it in place of Pi's system and first user
  message. Pi's later messages (the turn's tool calls and results) follow.
  The tool roster on the wire is the program's, ``submit`` included.
* **Model calls.** Every call goes through the turn's metered ``dspy.LM``,
  so budgets, BYOK routing, usage metering and the served-model reveal are
  unchanged. Its stream chunks are relayed to Pi as they arrive.
* **Tools.** Each call runs the program's own tool object, so approvals,
  ``tool_start`` / ``tool_end`` events and wizard writes are unchanged.
  Calls run one at a time, except the calls of :data:`CONCURRENT_TOOLS`:
  Pi runs a reply's calls at the same time when all of them are in that set
  (SKY-1348). With code mode on, a script calls the tools (:mod:`.code_mode`).
* **Reply.** A ``submit`` the guard accepts ends the turn. A refusal is the
  tool result, as before. A ``submit`` beside another tool call is refused.
  At the loop budget the next call asks for ``submit`` in a message and
  turns the guard off. It does not force a named tool: Opus 5.5, Sonnet 5.5
  and Fable 5.x reject a forced named tool (SKY-1165). Pi gets only the
  ``submit`` calls of that reply, so a reply there with no ``submit`` ends
  the turn in plain text. A program with several outputs whose turn ends in
  plain text gets one more ``submit`` call, as ``dspy.ReActV2`` made, so
  every output field is filled. A turn that ends with no text and no
  ``submit`` also gets one more ``submit`` call, so it has a reply. So does
  a turn whose reply at the limit called another tool: its text is a plan,
  and it stays the reply only when that ``submit`` call fails.
* **Call count.** Every model call ends with a line that tells the model
  which call of the turn it is. The line is not part of the history.
* **Steering.** A waiting steer joins the prompt as a user message before
  the next model call, from the second call on.
* **Native tool calls only.** Every model gets the tools as native tool
  definitions, also a custom BYOK model that LiteLLM does not know. A host
  that refuses tools ends the turn with a clear error. DSPy's
  ``[[ ## tool_calls ## ]]`` text protocol is not used: thinking models
  often stopped before they wrote it (SKY-1330).

The setup agent and the workspace coding agent run here.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import functools
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, cast

import anyio
import anyio.to_thread
import dspy
import litellm
from dspy.adapters.base import _tool_result_content
from dspy.adapters.types.tool import ToolCalls
from dspy.utils.exceptions import format_error_for_lm

from ...billing.model_dispatch import mark_lm_prompt_cache
from ...storage.artifacts import make_well_formed
from .agent_program import SUBMIT_TOOL, AgentProgram, AppendOnlyChatAdapter
from .approval_choices import approval_comments
from .browser_tools import CONCURRENT_BROWSER_TOOLS
from .code import ModelToolsUnsupportedError, _extract_reasoning_token
from .code_mode import RUN_CODE_TOOL, CodeMode
from .code_mode_text import plain
from .deferred_tools import CORE_TOOLS, SEARCH_TOOL, DeferredTools, search_text
from .pi_bridge import (
    ARGS_PATCH_INTERVAL,
    CODE_MODE_EXTENSION,
    STREAMED_CONTENT_TOOLS,
    TOOL_BRIDGE_EXTENSION,
    PiEventTranslator,
    ToolOutcome,
    run_pi_turn,
    turn_stopped,
)
from .read_only_tools import READ_ONLY_TOOLS
from .repo_browser import script_reads
from .speculative_calls import EarlyCalls
from .steering import SteerInbox, claim_delivery, steer_applied
from .todo_tools import TodoState
from .tool_images import model_takes_images, result_images

logger = logging.getLogger(__name__)

# How long a stopped turn holds its lock for a tool thread to see the stop.
_TOOL_STOP_WAIT_SECONDS = 10.0
# Tools whose calls in one reply run at the same time. Pi runs a reply's calls one at a time when
# any of them is another tool. ``subagent_tasks`` waits for them, so it must not hold the tool lock.
# The names are subagents.SUBAGENT_TOOL and SUBAGENT_TASKS_TOOL; that module imports this one.
# ``TodoWrite`` goes in the reply of another call, so it must not make that reply's calls run in turn.
CONCURRENT_TOOLS = READ_ONLY_TOOLS | {"subagent", "subagent_tasks", "TodoWrite"} | CONCURRENT_BROWSER_TOOLS
_DELIVERED = "Delivered to the user."
_SUBMIT_NOT_ALONE = (
    "Not delivered: `submit` was called beside other tools, before their results existed. "
    "Read those results, then call `submit` alone."
)
# A provider that sends a whole artifact call in one chunk, and the
# whole-output fallbacks below, would fill the artifact pane in one step
# (SKY-1063). The relay sends that call's arguments in timed slices instead.
# Only the artifact tools stream into the pane, so other calls never wait. A
# chunk at or below _SLICE_ABOVE already reads as streamed, so it goes whole.
# The gap is above the translator interval, so Pi's timing jitter does not
# merge two slices into one patch. The wait budget holds the added wait to
# about one second for each model call.
_SLICE_ABOVE = 1000
_SLICE_CHARS = 200
_MAX_SLICES = 8
_SLICE_GAP_SECONDS = ARGS_PATCH_INTERVAL * 1.5
# The count line tells the model how many calls are left, so it submits an
# honest partial answer in time instead of at a forced call (SKY-1165).
_CALL_COUNT = "Model call {call} of {calls} in this turn. The last call must be `submit`."
_STEP_LIMIT = "The step limit is reached. Call `submit` now with your answer."
# A forced submit before the step limit (a program with several outputs that
# ended in plain text) must not claim the limit is reached (SKY-1165).
_SUBMIT_NOW = "Call `submit` now with your answer."


@dataclass
class _PaceBudget:
    """The waits one model call may still add between slices."""

    waits: int = _MAX_SLICES


def _without_text_reasoning(signature: type[dspy.Signature]) -> type[dspy.Signature]:
    """Drop ``dspy.Reasoning`` output fields from the step signature.

    DSPy would ask the model to write its thoughts as ``[[ ## next_thought ## ]]``
    text, which Pi would read as the reply. Models that reason do so on the
    native channel, which Pi streams as thinking.

    Args:
        signature: The program's step signature.

    Returns:
        The signature without text reasoning fields.
    """
    for name, field in signature.output_fields.items():
        if field.annotation is dspy.Reasoning:
            signature = signature.delete(name)
    return signature


def _wire_message(
    message: dict[str, Any], inline_thought: str = "", open_tag: str = "<think>"
) -> dict[str, Any] | None:
    """Keep the OpenAI chat fields of one of Pi's tail messages.

    The relay moves a reply's inline ``<think>`` block to
    ``reasoning_content`` so that Pi shows it as thinking, and Pi sends it
    back in that field. The block goes back in front of the content, as the
    model wrote it: hosts that send inline thinking expect it in the
    history (SKY-1330). Native reasoning goes back in ``reasoning_content``:
    hosts such as Moonshot reject a tool-call message without it, and
    LiteLLM drops or converts the field for hosts that do not take it. A
    reply with native and inline thinking comes back with both in one
    field, the inline part last, so the two parts are split. After a reply
    that streamed ``reasoning_details`` (OpenRouter, MiniMax), Pi sends back
    that field in place of ``reasoning_content``, so it is kept as it is;
    those hosts send no inline block.

    Args:
        message: A message from Pi's request.
        inline_thought: The inline thinking that the relay moved out of
            this reply, or ``""``. Only this reply's own block counts, so a
            native thought that ends with another reply's block stays whole.
        open_tag: The opening tag that the model wrote for this block.

    Returns:
        The message with only portable fields, or ``None`` to drop it.
    """
    role = message.get("role")
    if role == "assistant":
        content = message.get("content") or None
        thought = message.get("reasoning_content")
        native = None
        if isinstance(thought, str) and (content is None or isinstance(content, str)):
            stripped = thought.strip()
            inline = inline_thought if inline_thought and stripped.endswith(inline_thought) else ""
            if inline:
                content = f"{open_tag}{inline}{dict(_THINK_TAGS)[open_tag]}\n" + (content or "")
            native = stripped[: len(stripped) - len(inline)].rstrip() or None
        kept: dict[str, Any] = {"role": "assistant", "content": content}
        if native:
            kept["reasoning_content"] = native
        if message.get("reasoning_details"):
            kept["reasoning_details"] = message["reasoning_details"]
        if message.get("tool_calls"):
            kept["tool_calls"] = message["tool_calls"]
        return kept
    if role == "tool":
        return {"role": "tool", "tool_call_id": message.get("tool_call_id"), "content": message.get("content")}
    if role == "user":
        return {"role": "user", "content": message.get("content")}
    return None


_REPLAYED_THINKING = ("reasoning_content", "reasoning_details")
# Some hosts take no thinking on assistant messages, for example Groq:
# "property 'reasoning_content' is unsupported".
_THINKING_REFUSED = re.compile(r"reasoning_content|reasoning_details", re.IGNORECASE)


def _without_thinking(tail: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Return the tail without replayed native thinking, or ``None`` when it has none.

    Args:
        tail: The wire messages of the turn.

    Returns:
        A copy of the tail without the thinking fields, or ``None`` when no
        message has one.
    """
    if not any(field in message for message in tail for field in _REPLAYED_THINKING):
        return None
    return [{key: value for key, value in message.items() if key not in _REPLAYED_THINKING} for message in tail]


def _blocks(content: Any) -> list[Any]:
    """Return a message content as a list of content blocks.

    Args:
        content: A string, a list of blocks, or ``None``.

    Returns:
        The content blocks.
    """
    if isinstance(content, list):
        return content
    return [{"type": "text", "text": content}] if content else []


def _with_user_text(messages: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """Add text to the prompt as a user message, joined into a last user message.

    Args:
        messages: The chat messages.
        text: The text to add.

    Returns:
        New messages. A call never sends two user messages in a row.
    """
    last = messages[-1] if messages else {}
    if last.get("role") != "user":
        return [*messages, {"role": "user", "content": text}]
    if isinstance(last.get("content"), list):
        return [*messages[:-1], {**last, "content": [*last["content"], {"type": "text", "text": text}]}]
    return [*messages[:-1], {**last, "content": f"{last.get('content') or ''}\n\n{text}"}]


def _join_user_runs(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join each run of user messages into one user message.

    A steer after a user message, or user messages in Pi's own tail, can
    give user messages in a row; a call never sends that. Each part keeps its own text.

    Args:
        messages: The chat messages.

    Returns:
        The messages with no two user messages in a row.
    """
    out: list[dict[str, Any]] = []
    for message in messages:
        last = out[-1] if out else {}
        if message.get("role") != "user" or last.get("role") != "user":
            out.append(message)
        elif isinstance(last.get("content"), list) or isinstance(message.get("content"), list):
            joined = [*_blocks(last.get("content")), *_blocks(message.get("content"))]
            out[-1] = {**last, "content": joined}
        else:
            out[-1] = {**last, "content": f"{last.get('content') or ''}\n\n{message.get('content') or ''}"}
    return out


async def _in_thread(func: Callable[..., Any], args: dict[str, Any], *, own_thread: bool = False) -> Any:
    """Run a blocking tool off the event loop, and wait for the thread when cancelled.

    A cancel does not stop the thread, so this waits, bounded, until the
    thread sees the stop through :func:`~.pi_bridge.turn_stopped` and ends.
    A caller that holds the turn's lock keeps it until then.

    Args:
        func: The tool.
        args: Its arguments.
        own_thread: Run in a new thread, not in the loop's shared pool.

    Returns:
        The tool's value.
    """
    if own_thread:
        # ``subagent`` blocks its thread until a nested turn ends, and that turn's tools need threads
        # from the shared pool. Many of them in the pool would leave none. Overlapping reads also
        # stay out of the pool, so that they cannot fill it for the other turns.
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="concurrent-tool")
        call = functools.partial(contextvars.copy_context().run, functools.partial(func, **args))
        work = asyncio.ensure_future(asyncio.get_running_loop().run_in_executor(pool, call))
        pool.shutdown(wait=False)
    else:
        work = asyncio.ensure_future(asyncio.to_thread(func, **args))
    work.add_done_callback(lambda done: done.cancelled() or done.exception())
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        _, running = await asyncio.wait({work}, timeout=_TOOL_STOP_WAIT_SECONDS)
        if running:
            logger.warning("A tool thread still runs %.0f s after its turn stopped", _TOOL_STOP_WAIT_SECONDS)
        raise


def _chunk_json(chunk: Any) -> str:
    """Serialize one LiteLLM stream chunk for Pi.

    Args:
        chunk: A LiteLLM ``ModelResponseStream``.

    Returns:
        The chunk as OpenAI JSON.
    """
    return chunk.model_dump_json(exclude_none=True)


def _wire_call(index: int, call: Any) -> dict[str, Any]:
    """Render one LM tool call as an OpenAI stream tool-call delta.

    Args:
        index: The call's position in the message.
        call: A LiteLLM tool call object, or the same shape as a dict.

    Returns:
        The tool-call delta.
    """
    if isinstance(call, dict):
        function = call.get("function") or {}
        call_id, name, arguments = call.get("id"), function.get("name"), function.get("arguments")
    else:
        call_id, name, arguments = call.id, call.function.name, call.function.arguments
    return {
        "index": index,
        "id": call_id or f"call_{index}",
        "type": "function",
        "function": {"name": name, "arguments": arguments or "{}"},
    }


def output_chunk(output: Any) -> str:
    """Turn a whole LM output (a cache hit streams nothing) into one stream chunk.

    Args:
        output: One ``dspy.LM`` output: the text, or a dict with ``text``,
            ``reasoning_content`` and ``tool_calls``.

    Returns:
        One OpenAI stream chunk carrying the full message.
    """
    if not isinstance(output, dict):
        output = {"text": output}
    delta: dict[str, Any] = {"role": "assistant", "content": output.get("text") or ""}
    if output.get("reasoning_content"):
        delta["reasoning_content"] = output["reasoning_content"]
    calls = output.get("tool_calls") or []
    if calls:
        delta["tool_calls"] = [_wire_call(index, call) for index, call in enumerate(calls)]
    return json.dumps(
        {
            "id": "skynet-relay",
            "object": "chat.completion.chunk",
            "model": "skynet-relay",
            "choices": [{"index": 0, "delta": delta, "finish_reason": "tool_calls" if calls else "stop"}],
        }
    )


# Longest first: "<think>" is not a prefix of "<thinking>", but both share "<think".
_THINK_TAGS = (("<thinking>", "</thinking>"), ("<think>", "</think>"), ("<mm:think>", "</mm:think>"))


class _InlineThinking:
    """Split a reply's leading ``<think>`` block from its content while it streams.

    Some hosts (Fireworks and OpenRouter MiniMax, many OpenAI-compatible
    BYOK endpoints) send the thinking inline in the content. LiteLLM strips
    it only from a whole reply, so a streamed reply keeps it in the content.
    A host that moves the thinking to its own field can leave the closing
    tag at the start of the content; that tag is dropped (SKY-1747).
    Text that may be the start of a tag waits for the next chunk.
    """

    def __init__(self) -> None:
        """Start before the reply's first character."""
        self._state = "start"
        self._pending = ""
        self._close = ""
        self.open_tag = "<think>"
        self.thought = ""

    def feed(self, text: str) -> tuple[str, str]:
        """Take one content piece and split it.

        Args:
            text: The next content piece.

        Returns:
            The thinking and the content that can go out now.
        """
        if self._state == "done":
            return "", text
        self._pending += text
        if self._state == "start":
            head = self._pending.lstrip()
            tag = next(((open_, close) for open_, close in _THINK_TAGS if head.startswith(open_)), None)
            if tag is None:
                if any(mark.startswith(head) for pair in _THINK_TAGS for mark in pair):
                    return "", ""
                stray = next((close for _, close in _THINK_TAGS if head.startswith(close)), None)
                content = self._pending if stray is None else head[len(stray) :].lstrip()
                self._state, self._pending = "done", ""
                return "", content
            self.open_tag, self._close = tag
            self._state, self._pending = "inside", head[len(self.open_tag) :]
        end = self._pending.find(self._close)
        if end >= 0:
            thinking, content = self._pending[:end], self._pending[end + len(self._close) :].lstrip()
            self._state, self._pending = "done", ""
            self.thought += thinking
            return thinking, content
        # Hold back a tail that may be the start of the closing tag.
        keep = next(
            (size for size in range(len(self._close) - 1, 0, -1) if self._pending.endswith(self._close[:size])), 0
        )
        thinking = self._pending[: len(self._pending) - keep]
        self._pending = self._pending[len(thinking) :]
        self.thought += thinking
        return thinking, ""

    def flush(self) -> tuple[str, str]:
        """Release the held text when the reply ends.

        Returns:
            The thinking and the content still held.
        """
        held, self._pending = self._pending, ""
        if self._state == "inside":
            self.thought += held
            return held, ""
        # A tool-call turn can carry the leftover closing tag and no other text.
        return "", "" if held.strip() in {close for _, close in _THINK_TAGS} else held


def _split_inline_thinking(text: str, inline: _InlineThinking) -> tuple[str, str]:
    """Split a whole reply into its leading inline ``<think>`` block and its content.

    A cache hit streams nothing, so its whole reply goes through the same
    split as the live deltas. A reply cut off inside the block has no content.

    Args:
        text: The assembled reply.
        inline: A new splitter. It keeps the block's text and tag for the replay.

    Returns:
        The thinking and the reply's content.
    """
    thinking, content = inline.feed(text)
    more, rest = inline.flush()
    return thinking + more, content + rest


def _visible_thinking(chunk: Any, inline: _InlineThinking) -> str:
    """Serialize one native stream chunk so that Pi shows its thinking as it arrives.

    Pi shows only ``reasoning_content``, ``reasoning`` and
    ``reasoning_text`` as thinking. It keeps ``reasoning_details`` (MiniMax
    ``reasoning_split``, OpenRouter) as replay data only, so their text gets
    a copy in ``reasoning_content``. Pi has no ``<think>`` handling, so a
    leading inline block moves from the content to ``reasoning_content``.
    Without that, the user sees the thinking as the reply, and a reply of
    thinking only does not count as silent (SKY-1330).

    Args:
        chunk: A LiteLLM ``ModelResponseStream``.
        inline: The reply's inline thinking splitter.

    Returns:
        The chunk as OpenAI JSON.
    """
    chunk_json = _chunk_json(chunk)
    choices = getattr(chunk, "choices", None) or []
    if not choices:
        return chunk_json
    raw = getattr(choices[0].delta, "content", None) or ""
    inline_thinking, content = inline.feed(raw)
    if getattr(choices[0], "finish_reason", None):
        held_thinking, held_content = inline.flush()
        inline_thinking, content = inline_thinking + held_thinking, content + held_content
    native = getattr(choices[0].delta, "reasoning_content", None) or ""
    thinking = native or _extract_reasoning_token(chunk) or ""
    thinking += inline_thinking
    if thinking == native and content == raw:
        return chunk_json
    data = json.loads(chunk_json)
    delta = data["choices"][0].setdefault("delta", {})
    if content:
        delta["content"] = content
    else:
        delta.pop("content", None)
    if thinking:
        delta["reasoning_content"] = thinking
    return json.dumps(data)


def _sliced(chunk: dict[str, Any], names: dict[int, str]) -> list[dict[str, Any]]:
    """Split a chunk whose artifact tool-call arguments are long into several chunks.

    Pi sends one ``toolcall_delta`` for each chunk, so a call that arrives
    whole would reach the artifact pane as one patch (SKY-1063).

    Args:
        chunk: One OpenAI stream chunk.
        names: The tool name of each call index seen so far in this stream.
            Later chunks of a streamed call carry no name.

    Returns:
        The chunk alone, or its pieces in order. The first piece keeps the
        text. The first piece of each call keeps that call's id and name. The
        last piece keeps the finish reason and the usage.
    """
    choices = chunk.get("choices") or []
    calls = ((choices[0].get("delta") or {}).get("tool_calls") or []) if len(choices) == 1 else []
    calls = [
        {**call, "index": position if call.get("index") is None else call["index"]}
        for position, call in enumerate(calls)
    ]

    def sliceable(call: dict[str, Any]) -> bool:
        """Tell whether a call streams into the pane and has long arguments.

        Args:
            call: One tool-call delta, with its index set.

        Returns:
            True when the relay should send the call in slices.
        """
        function = call.get("function") or {}
        name = function.get("name") or names.get(call["index"])
        return name in STREAMED_CONTENT_TOOLS and len(function.get("arguments") or "") > _SLICE_ABOVE

    if not any(sliceable(call) for call in calls):
        return [chunk]
    choice = choices[0]
    deltas: list[dict[str, Any]] = []
    for call in calls:
        function = call.get("function") or {}
        arguments = function.get("arguments") or ""
        size = max(_SLICE_CHARS, -(-len(arguments) // _MAX_SLICES)) if sliceable(call) else max(len(arguments), 1)
        deltas.append({"tool_calls": [{**call, "function": {**function, "arguments": arguments[:size]}}]})
        for start in range(size, len(arguments), size):
            part = {"index": call["index"], "function": {"arguments": arguments[start : start + size]}}
            deltas.append({"tool_calls": [part]})
    deltas[0] = {**{key: value for key, value in choice["delta"].items() if key != "tool_calls"}, **deltas[0]}
    pieces = []
    for number, delta in enumerate(deltas):
        last = number == len(deltas) - 1
        piece = {key: value for key, value in chunk.items() if last or key != "usage"}
        piece["choices"] = [{**choice, "delta": delta, "finish_reason": choice.get("finish_reason") if last else None}]
        pieces.append(piece)
    return pieces


async def _paced(chunk_json: str, names: dict[int, str], budget: _PaceBudget) -> AsyncIterator[str]:
    """Relay one chunk to Pi, as timed pieces when an artifact call in it is long.

    Pieces sent at once would reach the browser in one read and show in one
    render, so a short wait between them lets the pane fill in steps. When the
    budget of the model call is used up, the pieces go without a wait.

    Args:
        chunk_json: One OpenAI stream chunk as JSON.
        names: The tool name of each call index seen so far in this stream.
        budget: The waits this model call may still add.

    Yields:
        The chunk, or its pieces, as JSON strings.
    """
    pieces = _sliced(json.loads(chunk_json), names)
    if len(pieces) == 1:
        yield chunk_json
        return
    for number, piece in enumerate(pieces):
        if number and budget.waits > 0:
            budget.waits -= 1
            await asyncio.sleep(_SLICE_GAP_SECONDS)
        yield json.dumps(piece)


def _submit_only(chunk_json: str, names: dict[int, str]) -> str:
    """Drop the tool calls other than ``submit`` from one native stream chunk.

    Pi runs every call it gets, and no model call follows the step limit, so
    another call there would run past the budget and end the turn with no
    reply. A reply with no ``submit`` ends in plain text instead, and the
    caller makes one forced ``submit`` call (SKY-1165).

    Args:
        chunk_json: One OpenAI stream chunk as JSON.
        names: The tool name of each call index seen so far in this stream.

    Returns:
        The chunk as JSON, without those calls.
    """
    chunk = json.loads(chunk_json)
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") or {}
        if delta.get("tool_calls"):
            kept = [call for call in delta["tool_calls"] if names.get(call.get("index") or 0) == SUBMIT_TOOL]
            if kept:
                delta["tool_calls"] = kept
            else:
                del delta["tool_calls"]
        if choice.get("finish_reason") == "tool_calls" and SUBMIT_TOOL not in names.values():
            choice["finish_reason"] = "stop"
    return json.dumps(chunk)


async def _tools_checked(stream: AsyncIterator[Any]) -> AsyncIterator[Any]:
    """Relay an LM stream, and name the error when the host refuses the tools.

    Args:
        stream: The LM call's chunks.

    Yields:
        The same chunks.

    Raises:
        ModelToolsUnsupportedError: When the host refuses the tool list.
    """
    try:
        async for chunk in stream:
            yield chunk
    except litellm.BadRequestError as error:
        if _tools_refused(error):
            raise ModelToolsUnsupportedError(str(error)) from error
        raise


def _held_chunk(thinking: str, content: str) -> str:
    """Return a chunk with the text that the inline splitter still held at the stream's end.

    Args:
        thinking: The held thinking.
        content: The held content.

    Returns:
        One OpenAI stream chunk.
    """
    delta: dict[str, Any] = {"role": "assistant"}
    if content:
        delta["content"] = content
    if thinking:
        delta["reasoning_content"] = thinking
    return json.dumps(
        {
            "id": "skynet-relay",
            "object": "chat.completion.chunk",
            "model": "skynet-relay",
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
    )


def stop_chunk() -> str:
    """Return a chunk that ends Pi's run with no output.

    Returns:
        One OpenAI stream chunk.
    """
    return json.dumps(
        {
            "id": "skynet-relay",
            "object": "chat.completion.chunk",
            "model": "skynet-relay",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": "stop"}],
        }
    )


# A host that cannot take tools says so in many ways: "tools is not
# supported", "Function calling is not enabled", "Unrecognized request
# argument supplied: tools", vLLM's "auto" tool choice needs
# --enable-auto-tool-choice. Every 400 that names tools or function calls
# counts, except one about ``parallel_tool_calls``: the relay retries that
# call without the field. The chat shows the host's own
# text after a hedged hint, so a 400 about something else on the tool list
# still names its real cause.
_TOOLS_MENTION = re.compile(r"tool|function.?call", re.IGNORECASE)
# A broken tool message in the history names tools too, but any host
# rejects it, so the hint would mislead. Gemini says "function response",
# Anthropic names ``tool_use`` blocks, and Moonshot an "assistant tool call
# message".
_TOOL_HISTORY_ERROR = re.compile(
    r"tool_call_id|tool_use|tool_result|role\W+tool\b|tool messages?\b|tool.?call messages?\b|function.?response",
    re.IGNORECASE,
)


def _tools_refused(error: BaseException) -> bool:
    """Tell whether an LM error is the host rejecting the turn's tool calls.

    Args:
        error: The error of one LM call.

    Returns:
        True for a bad request that names tools or function calls, other
        than a context overflow, a broken tool message in the history, or
        thinking that the host does not take, or ``parallel_tool_calls``.
    """
    if not isinstance(error, litellm.BadRequestError) or isinstance(error, litellm.ContextWindowExceededError):
        return False
    text = str(error)
    return (
        bool(_TOOLS_MENTION.search(text))
        and not _TOOL_HISTORY_ERROR.search(text)
        and not _THINKING_REFUSED.search(text)
        and "parallel_tool_calls" not in text
    )


def _single_call_kwargs(model: str) -> dict[str, Any]:
    """Return ``parallel_tool_calls=False`` when the model's LiteLLM route accepts it.

    LiteLLM refuses the field for some routes (for example ``ollama_chat`` and
    ``zai``) with a bad request that names tools, which would end the turn as
    "does not support tool calls". Pi runs every call of a reply, so a route
    without the field still works.

    Args:
        model: The LM's LiteLLM model id.

    Returns:
        The extra completion arguments.
    """
    # LiteLLM prints its "Provider List" banner to stdout for a model with no
    # known provider, so such a model skips the probe and gets no field.
    if model.split("/", 1)[0] not in litellm.provider_list and model not in litellm.model_cost:
        return {}
    supported = litellm.get_supported_openai_params(model=model) or []
    return {"parallel_tool_calls": False} if "parallel_tool_calls" in supported else {}


def _used_tools(history: Any) -> set[str]:
    """Collect the tools that the earlier turns called.

    Args:
        history: The program's ``history`` input.

    Returns:
        The tool names in its traces.
    """
    messages = getattr(history, "messages", history) or []
    return {
        call.name
        for message in messages
        if isinstance(message.get("tool_calls"), ToolCalls)
        for call in message["tool_calls"].tool_calls
    }


class _ToolCallingLM:
    """Show the turn's LM to DSPy as one that takes native tool calls.

    Pi needs native tool calls from every model. LiteLLM's capability map does
    not know custom BYOK models, so DSPy would hide the tools from them and
    ask for its text protocol instead, which thinking models often skip.
    """

    supports_function_calling = True

    def __init__(self, lm: Any) -> None:
        """Wrap the LM.

        Args:
            lm: The turn's language model.
        """
        self._lm = lm

    def __getattr__(self, name: str) -> Any:
        """Read every other attribute from the wrapped LM.

        Args:
            name: The attribute name.

        Returns:
            The wrapped LM's attribute.
        """
        # Read through __dict__: a copy or unpickle calls this before _lm is set.
        lm = self.__dict__.get("_lm")
        if lm is None:
            raise AttributeError(name)
        return getattr(lm, name)


class ReactOnPi:
    """The :class:`~.pi_bridge.PiTurnHandlers` of one :class:`AgentProgram` turn."""

    def __init__(
        self,
        react: AgentProgram,
        inputs: dict[str, Any],
        lm: dspy.LM,
        *,
        translator: PiEventTranslator,
        output_field: str,
        steer_inbox: SteerInbox | None = None,
        code_mode: CodeMode | None = None,
        todo: TodoState | None = None,
    ) -> None:
        """Render the turn's prompt prefix and bind the program's tools.

        Args:
            react: The program; its tools, guarded ``submit`` and loop budget apply.
            inputs: The program's inputs, ``history`` included.
            lm: The turn's language model.
            translator: The turn's event translator; a refused submit takes
                back the reply it streamed.
            output_field: The ``submit`` argument that holds the reply.
            steer_inbox: The turn's steer inbox, or ``None``.
            code_mode: The turn's ``run_code`` tool, or ``None`` when code mode is off.
            todo: The turn's to-do list, for the app's notes about it, or ``None``.
        """
        self._react = react
        self._todo = todo
        self._lm = lm
        self.image_input = model_takes_images(str(getattr(lm, "model", "")))
        self._translator = translator
        self._output_field = output_field
        self._inbox = steer_inbox
        self._adapter = AppendOnlyChatAdapter()
        # A program with a concurrent tool lets the model call it several times in one reply.
        self._lm_kwargs: dict[str, Any] = (
            {} if CONCURRENT_TOOLS & set(react.tools) else _single_call_kwargs(getattr(lm, "model", ""))
        )
        signature = _without_text_reasoning(react.react.signature)
        call_inputs = {**inputs, "tools": list(react.tools.values())}
        self._signature = self._adapter._call_preprocess(
            cast(dspy.BaseLM, _ToolCallingLM(lm)), self._lm_kwargs, signature, call_inputs
        )
        self._prefix = self._adapter.format(self._signature, [], call_inputs)
        self._used = _used_tools(inputs.get("history"))
        self._defer(self._lm_kwargs.get("tools") or [])
        self.code_mode = code_mode
        if code_mode is not None:
            specs = [spec["function"] for spec in self._lm_kwargs.get("tools") or []]
            code_mode.bind(
                [spec for spec in specs if spec["name"] in react.tools],
                self._run_nested,
                self._offer_code,
                images=self.image_input,
                ran_before=RUN_CODE_TOOL in self._used,
            )
        self.early = (
            EarlyCalls(self._run_tool, react.tools, code_mode.others_work)
            if code_mode is not None
            else EarlyCalls(self._run_tool, react.tools)
        )
        self._steers: list[tuple[int, dict[str, Any]]] = []
        self._calls = 0
        self._forcing = False
        self._last_tools: list[str] = []
        # Set when the reply at the step limit called a tool other than
        # submit: its text is a plan, not an answer, so the turn gets the
        # forced submit (SKY-1165).
        self.dropped_call = False
        self._tail: list[dict[str, Any]] = []
        # The messages of the turn's earlier Pi runs, which a later run does not send back.
        self._earlier: list[dict[str, Any]] = []
        # The inline thinking of each reply of this turn, in order; "" for none.
        self._inline_thoughts: list[tuple[str, str]] = []
        # Turned off for the rest of the turn when the host refuses the
        # replayed thinking fields.
        self._replay_thinking = True
        self._lock = asyncio.Lock()
        self.reply: str | None = None
        self.outputs: dict[str, Any] | None = None

    def _defer(self, tools: list[dict[str, Any]]) -> None:
        """Set the turn's tool list, with the rare tools behind a search when it is long.

        Args:
            tools: The wire specs of the tools.
        """
        self._deferred = DeferredTools((spec["function"] for spec in tools), CORE_TOOLS | {SUBMIT_TOOL, RUN_CODE_TOOL})
        if self._deferred:
            tools = [*tools, {"type": "function", "function": self._deferred.search_spec()}]
            # A tool an earlier turn used stays loaded, so a follow-up needs no second search.
            self._deferred.load(self._used)
        if tools:
            self._lm_kwargs["tools"] = tools

    def _offer_code(self, spec: dict[str, Any], nested: frozenset[str]) -> None:
        """Show the model ``run_code`` in place of the tools that a script can call.

        Pi keeps every tool, so a direct call of a hidden one still works.

        Args:
            spec: The function spec of ``run_code``.
            nested: The names of the tools that a script can call.
        """
        hidden = nested | {SEARCH_TOOL}
        direct = [tool for tool in self._lm_kwargs["tools"] if tool["function"]["name"] not in hidden]
        self._defer([*direct, {"type": "function", "function": spec}])

    async def _run_nested(self, name: str, args: dict[str, Any]) -> Any:
        """Run a script's tool call, or give it the result of its early call.

        Args:
            name: The tool name.
            args: The call's arguments.

        Returns:
            The tool's value.
        """
        return await self.early.run(name, args, functools.partial(self._run_tool, name, args))

    async def _run_tool(self, name: str, args: dict[str, Any]) -> Any:
        """Run a call of a script, or an early call, with the program's own tool object.

        Args:
            name: The tool name.
            args: The call's arguments.

        Returns:
            The tool's value.
        """
        # No lock: code mode keeps apart the calls that change the same thing.
        return await _in_thread(self._react.tools[name], args, own_thread=True)

    async def code_step(self, body: dict[str, Any]) -> dict[str, Any]:
        """Answer one request of the code-mode extension.

        Args:
            body: ``{step, ...}``.

        Returns:
            The JSON body, with ``ok``.
        """
        if self.code_mode is None:
            return {"ok": False, "error": "Code mode is off."}
        if body.get("step") == "guess":
            return await self._guess_step(body)
        reply = await self.code_mode.step(body)
        if body.get("step") == "ready" and reply.get("ok"):
            reply["early"] = sorted(self.early.names)
        elif body.get("step") == "end":
            self.early.clear()
        return reply

    async def _guess_step(self, body: dict[str, Any]) -> dict[str, Any]:
        """Start a call that the trial run of a partial script made, and wait for its value.

        Args:
            body: ``{name, args, nth}``.

        Returns:
            ``{ok, value}``, or only ``ok`` when there is no value.
        """
        args = body["args"] if isinstance(body.get("args"), dict) else {}
        # The tool must answer as it answers a script, and the guess copies this context when it starts.
        token = script_reads.set(True)
        try:
            guess = self.early.guess(str(body.get("name")), args, int(body.get("nth") or 0))
        finally:
            script_reads.reset(token)
        if guess is None:
            return {"ok": False}
        try:
            return {"ok": True, "value": plain(await self.early.value(guess))}
        except LookupError:
            return {"ok": False}

    def tool_specs(self) -> list[dict[str, Any]]:
        """Return the program's tools as the model sees them.

        Returns:
            One ``{name, description, parameters, concurrent}`` dict per tool.
            ``concurrent`` tells Pi that the tool's calls may run at the same time.
        """
        return [
            {
                "name": spec["function"]["name"],
                "description": spec["function"].get("description") or "",
                "parameters": spec["function"].get("parameters") or {"type": "object", "properties": {}},
                "concurrent": spec["function"]["name"] in CONCURRENT_TOOLS,
            }
            for spec in self._lm_kwargs.get("tools")
            or [tool.format_as_litellm_function_call() for tool in self._react.tools.values()]
        ]

    async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        """Run one tool call with the program's own tool object.

        Args:
            name: The tool name.
            args: The call's arguments.

        Returns:
            The result text for Pi.
        """
        if self._deferred and name == SEARCH_TOOL:
            return ToolOutcome(search_text(self._deferred.search(args), schemas=False))
        tool = self._react.tools.get(name)
        if name in CONCURRENT_TOOLS and tool is not None:
            # Not under the lock: the calls of one reply run at the same time, each on its own.
            return await self._run(name, tool, args, own_thread=True)
        async with self._lock:
            if name == SUBMIT_TOOL:
                return await self._submit(args)
            if tool is None:
                # A bare "Unknown tool" left the agent claiming the action happened anyway (SKY-745).
                callable_tools = ", ".join(self._react.tools)
                return ToolOutcome(f"Unknown tool: {name}. You can call: {callable_tools}.", is_error=True)
            return await self._run(name, tool, args)

    async def _run(self, name: str, tool: Any, args: dict[str, Any], *, own_thread: bool = False) -> ToolOutcome:
        """Run one tool off the event loop and turn its value or failure into the result for Pi.

        Args:
            name: The tool name.
            tool: The program's tool object.
            args: The call's arguments.
            own_thread: Run in a new thread, not in the loop's shared pool.

        Returns:
            The result text, or the error for this call only.
        """
        comments: list[str] = []
        approval_comments.set(comments)
        try:
            # Gated tools block on the event loop for approvals, so they run off it.
            with self.early.write(name):
                value = await _in_thread(tool, args, own_thread=own_thread)
        except Exception as error:
            text = f"Execution error in {name}: {format_error_for_lm(error, traceback_frames=5)}"
            return ToolOutcome("\n\n".join([text, *comments]), is_error=True)
        # A model that reads no images gets the text only, which names the saved file.
        return ToolOutcome(
            "\n\n".join([_tool_result_content(value), *comments]),
            images=result_images(value) if self.image_input else (),
        )

    async def _submit(self, args: dict[str, Any]) -> ToolOutcome:
        """Run the guarded ``submit`` and end the turn when it is accepted.

        Args:
            args: The submit call's arguments.

        Returns:
            ``Delivered to the user.`` with ``terminate``, or the refusal.
        """
        if self.reply is not None:
            return ToolOutcome(_DELIVERED, terminate=True)
        if any(tool != SUBMIT_TOOL for tool in self._last_tools):
            self._translator.retract()
            return ToolOutcome(_SUBMIT_NOT_ALONE)
        self._react._forcing = self._forcing
        try:
            value = await _in_thread(self._react.tools[SUBMIT_TOOL], args)
        except Exception as error:
            self._translator.retract()
            return ToolOutcome(
                f"Execution error in {SUBMIT_TOOL}: {format_error_for_lm(error, traceback_frames=5)}", is_error=True
            )
        finally:
            self._react._forcing = False
        if isinstance(value, dict):
            self.outputs = value
            self.reply = str(value.get(self._output_field) or "")
            return ToolOutcome(_DELIVERED, terminate=True)
        self._translator.retract()
        return ToolOutcome(_tool_result_content(value))

    async def _take_steers(self, anchor: int) -> None:
        """Move waiting steer messages into the prompt, at the current end.

        Args:
            anchor: How many of Pi's tail messages precede the steer.
        """
        inbox = self._inbox
        if inbox is None or self._calls < 2:
            return
        try:
            taken = await asyncio.to_thread(inbox.store.take, inbox.owner, inbox.steer_key, max_chars=inbox.max_chars)
        except Exception:
            logger.exception("Failed to read steer messages for an agent turn")
            return
        if not taken or not await asyncio.to_thread(claim_delivery, inbox, taken):
            return
        text = "\n\n".join(message for _, message in taken)
        if inbox.on_taken is not None:
            try:
                await asyncio.to_thread(inbox.on_taken, text)
            except Exception:
                logger.exception("Failed to store a steered user message")
        event = steer_applied(taken)
        content = self._adapter.format_user_message_content(self._signature, {inbox.input_field: event["data"]["text"]})
        self._steers.append((anchor, {"role": "user", "content": content}))
        inbox.emit(event)

    def _messages(self, tail: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Assemble the prompt: the rendered prefix, Pi's tail, and steers at their places.

        Args:
            tail: Pi's messages after its first user message.

        Returns:
            The chat messages for the model, with prompt-cache breakpoints on
            a route that takes them. The last message carries the call count
            and, on a forced call, the request to submit. Only a call past
            ``max_iters`` says that the step limit is reached.
        """
        messages = list(self._prefix)
        steers = iter(self._steers)
        pending = next(steers, None)
        for position, message in enumerate([*tail, None]):
            while pending is not None and pending[0] == position:
                messages.append(pending[1])
                pending = next(steers, None)
            if message is not None:
                messages.append(message)
        calls = self._react.max_iters + 1
        # A forced submit after the limit call is past the budget; the count
        # stops at the limit so the line never says "call 7 of 6".
        note = _CALL_COUNT.format(call=min(self._calls, calls), calls=calls)
        if self._forcing:
            note = f"{note}\n\n{_STEP_LIMIT if self._calls > self._react.max_iters else _SUBMIT_NOW}"
        # The note joins a last user message, so a call never sends two user
        # messages in a row.
        messages = _with_user_text(_join_user_runs(messages), note)
        return mark_lm_prompt_cache(str(getattr(self._lm, "model", "")), messages)

    def _call_kwargs(self) -> dict[str, Any]:
        """Return the LM kwargs for the next call.

        At the budget a native call gets ``tool_choice: auto``, never a named
        tool, and keeps its effort: the step-limit message asks for ``submit``.

        Returns:
            The kwargs.
        """
        kwargs = dict(self._lm_kwargs)
        if self._deferred:
            kwargs["tools"] = [spec for spec in kwargs["tools"] if not self._deferred.waiting(spec["function"]["name"])]
        if self._forcing:
            kwargs["tool_choice"] = "auto"
        return kwargs

    async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
        """Answer one of Pi's model calls through the turn's metered LM.

        Args:
            body: Pi's chat-completions request.

        Yields:
            OpenAI stream chunks as JSON strings.
        """
        self._calls += 1
        # What the script of the last reply did not take, no later script will take.
        self.early.clear()
        if self.code_mode is not None:
            self.code_mode.new_reply()
        raw = body.get("messages") or []
        first_user = next((i for i, message in enumerate(raw) if message.get("role") == "user"), len(raw))
        tail = list(self._earlier)
        replies = 0
        for message in raw[first_user + 1 :]:
            block = ("", "<think>")
            if message.get("role") == "assistant":
                # Pi sends this turn's replies back in order, one per earlier call.
                block = self._inline_thoughts[replies] if replies < len(self._inline_thoughts) else block
                replies += 1
            if kept := _wire_message(message, *block):
                tail.append(kept)
        if not self._replay_thinking:
            tail = _without_thinking(tail) or tail
        # Kept before the stop below, so a forced submit after the step limit
        # sees the last step's call and result.
        self._tail = tail
        if self.reply is not None or self._calls > self._react.max_iters + 1:
            self._inline_thoughts.append(("", "<think>"))
            yield stop_chunk()
            return
        if self._calls == self._react.max_iters + 1 and (more := self._owed()):
            # The forced submit is never refused, so the missing work gets its own step before it.
            self._react.max_iters += 1
            self._steers.append((len(tail), {"role": "user", "content": more}))
        self._forcing = self._calls == self._react.max_iters + 1
        await self._take_steers(len(tail))
        if self._todo is not None and (text := self._todo.note(silent=self._forcing)):
            self._steers.append((len(tail), {"role": "user", "content": text}))
        messages = self._messages(tail)
        budget = _PaceBudget()
        names: dict[int, str] = {}
        streamed = False
        result: list[Any] = []
        inline = _InlineThinking()
        while True:
            stream = self._streamed_call(messages, self._call_kwargs(), result)
            try:
                async for chunk in _tools_checked(stream):
                    streamed = True
                    for choice in getattr(chunk, "choices", None) or []:
                        for call_delta in getattr(choice.delta, "tool_calls", None) or []:
                            name = getattr(call_delta.function, "name", None) if call_delta.function else None
                            if name:
                                names[call_delta.index or 0] = name
                    chunk_json = _visible_thinking(chunk, inline)
                    async for piece in _paced(
                        _submit_only(chunk_json, names) if self._forcing else chunk_json, names, budget
                    ):
                        yield piece
            except litellm.BadRequestError as error:
                if not streamed and self._parallel_refused(error):
                    continue
                retry = None if streamed else self._thinking_refused(error, tail)
                if retry is None:
                    raise
                tail = self._tail = retry
                messages = self._messages(tail)
                continue
            break
        # A host that ends the stream with no finish_reason leaves a short
        # reply such as "<" or "</thi" held back as a possible tag.
        held_thinking, held_content = inline.flush()
        if held_thinking or held_content:
            yield _held_chunk(held_thinking, held_content)
        (outputs,) = result
        if not streamed:
            output = outputs[0] if outputs else ""
            if isinstance(output, str):
                output = {"text": output}
            if isinstance(output, dict) and output.get("text"):
                inline = _InlineThinking()
                thinking, text = _split_inline_thinking(output["text"], inline)
                if text != output["text"]:
                    joined = "\n".join(part for part in (output.get("reasoning_content"), thinking) if part)
                    output = {**output, "text": text, "reasoning_content": joined}
            calls = (output.get("tool_calls") or []) if isinstance(output, dict) else []
            if self._forcing and isinstance(output, dict):
                kept = [call for call in calls if _wire_call(0, call)["function"]["name"] == SUBMIT_TOOL]
                self.dropped_call = len(kept) < len(calls)
                calls = kept
                output = {**output, "tool_calls": calls}
            for index, call in enumerate(calls):
                names[index] = _wire_call(index, call)["function"]["name"]
            async for piece in _paced(output_chunk(output), names, budget):
                yield piece
        self._inline_thoughts.append((inline.thought.strip(), inline.open_tag))
        self._last_tools = [names[index] for index in sorted(names) if not self._forcing or names[index] == SUBMIT_TOOL]
        if self._forcing and streamed:
            self.dropped_call = any(name != SUBMIT_TOOL for name in names.values())

    def _owed(self) -> str | None:
        """Ask the program for work that this turn must still do.

        Returns:
            The text for the model, or ``None``.
        """
        return self._react.owed(True) if self._react.owed is not None else None

    def go_on(self, final_text: str) -> str | None:
        """Prepare one more Pi run when the model ended in text and its turn still has work.

        Args:
            final_text: The text of the model's final message.

        Returns:
            The first message of the next run, or ``None`` when the turn can end.
        """
        if self.outputs is not None or (more := self._owed()) is None:
            return None
        said = [{"role": "assistant", "content": final_text}] if final_text else []
        self._earlier = [*self._tail, *said, {"role": "user", "content": more}]
        self._inline_thoughts = []
        self.dropped_call = False
        self._react.max_iters = max(self._react.max_iters, self._calls + 1)
        return more

    async def force_submit(self, final_text: str) -> None:
        """Make one ``submit`` call with the guard off after a plain-text final message.

        The call goes through the turn's metered LM with a message that asks
        for ``submit``, as ``dspy.ReActV2``'s forced submit
        did with a forced tool. A reply that still has no ``submit``, or a
        ``submit`` whose arguments are not JSON, leaves :attr:`outputs`
        unset. A stopped parent
        turn (a coding-agent hand-off) gets no forced call.

        Args:
            final_text: The text of the model's final message.
        """
        if turn_stopped():
            return
        self._calls += 1
        self._forcing = True
        tail = [*self._tail, {"role": "assistant", "content": final_text}] if final_text else self._tail
        while True:
            try:
                call = functools.partial(self._lm, messages=self._messages(tail), **self._call_kwargs())
                outputs = await anyio.to_thread.run_sync(call, abandon_on_cancel=True, limiter=anyio.CapacityLimiter(1))
            except litellm.ContextWindowExceededError as error:
                logger.warning("Forced submit failed: %s", error)
                return
            except litellm.BadRequestError as error:
                if self._parallel_refused(error):
                    continue
                if _tools_refused(error):
                    raise ModelToolsUnsupportedError(str(error)) from error
                retry = self._thinking_refused(error, tail)
                if retry is None:
                    raise
                tail = retry
                continue
            break
        output = outputs[0] if outputs else ""
        calls = (output.get("tool_calls") or []) if isinstance(output, dict) else []
        wire = [_wire_call(index, call)["function"] for index, call in enumerate(calls)]
        submit = next((call for call in wire if call["name"] == SUBMIT_TOOL), None)
        if submit is None:
            logger.warning("Forced submit returned no submit call")
            return
        try:
            args = make_well_formed(json.loads(submit["arguments"] or "{}"))
        except ValueError:
            logger.warning("Forced submit arguments are not JSON")
            return
        self._last_tools = [SUBMIT_TOOL]
        await self._submit(args)

    def _parallel_refused(self, error: litellm.BadRequestError) -> bool:
        """Drop ``parallel_tool_calls`` for the rest of the turn when the host refuses it.

        A custom OpenAI-compatible BYOK host can answer 400 to the field that
        LiteLLM lists for every ``openai/`` route.

        Args:
            error: The bad request of one LM call.

        Returns:
            True when the turn sent the field and the error names it, so the
            call can retry once without it.
        """
        if "parallel_tool_calls" not in self._lm_kwargs or "parallel_tool_calls" not in str(error):
            return False
        del self._lm_kwargs["parallel_tool_calls"]
        return True

    def _thinking_refused(
        self, error: litellm.BadRequestError, tail: list[dict[str, Any]]
    ) -> list[dict[str, Any]] | None:
        """Turn off the thinking replay when the host refuses it, and give the tail to retry with.

        Args:
            error: The bad request of one LM call.
            tail: The wire messages of that call.

        Returns:
            The tail without thinking fields for one retry, or ``None`` when
            the error is about something else or the tail has no thinking.
        """
        if not self._replay_thinking or not _THINKING_REFUSED.search(str(error)):
            return None
        stripped = _without_thinking(tail)
        if stripped is not None:
            self._replay_thinking = False
        return stripped

    async def _streamed_call(
        self, messages: list[dict[str, Any]], kwargs: dict[str, Any], result: list[Any]
    ) -> AsyncIterator[Any]:
        """Make one streamed LM call off the event loop and yield its chunks as they arrive.

        A streamed call keeps bytes on the wire while the model writes, so the
        request timeout only fires when the stream goes silent, as in Claude
        Code's and Codex's stream idle timeouts. A whole-reply call sends no
        byte until the model ends, so a long reply hit the timeout.

        Args:
            messages: The rendered prompt.
            kwargs: Extra LM call arguments.
            result: Gets the LM's outputs once the call ends. A cache hit
                streams no chunks and only fills it.

        Yields:
            LiteLLM stream chunks.
        """
        send, receive = anyio.create_memory_object_stream[Any](max_buffer_size=1024)

        def call() -> Any:
            """Run the LM call with its chunks sent to the relay stream.

            Returns:
                The LM's outputs.
            """
            with dspy.context(send_stream=send):
                return self._lm(messages=messages, **kwargs)

        async def run() -> Any:
            """Run the call off the event loop and close the stream after it.

            Returns:
                The LM's outputs.
            """
            async with send:
                # The wait for a model can take minutes. In the shared pool, one chat with many subagents
                # would leave no thread for the API routes of other users.
                return await anyio.to_thread.run_sync(call, limiter=anyio.CapacityLimiter(1))

        task = asyncio.ensure_future(run())
        # A turn that stops mid-stream closes the receive end, so the LM
        # thread's next send fails and nobody awaits the task. Read its error
        # here so asyncio does not log it as never retrieved.
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        async with receive:
            async for chunk in receive:
                yield chunk
        result.append(await task)


async def run_react_turn_on_pi(
    react: AgentProgram,
    inputs: dict[str, Any],
    lm: dspy.LM,
    *,
    emit: Callable[[dict[str, Any]], None],
    output_field: str,
    input_field: str,
    binary: str,
    pending_skip: frozenset[str],
    steer_inbox: SteerInbox | None = None,
    code_mode: CodeMode | None = None,
    todo: TodoState | None = None,
) -> str:
    """Run one program turn on Pi and return the reply.

    Args:
        react: The program.
        inputs: The program's inputs, ``history`` included.
        lm: The turn's language model.
        emit: Sends one stream event.
        output_field: The ``submit`` argument that holds the reply.
        input_field: The input that carries the user's message.
        binary: The ``pi`` executable.
        pending_skip: Tools that get no ``tool_pending`` row.
        steer_inbox: The turn's steer inbox, or ``None``.
        code_mode: The turn's ``run_code`` tool, or ``None`` when code mode is off.
        todo: The turn's to-do list, or ``None``.

    Returns:
        The accepted ``submit`` reply (from a forced ``submit`` when the
        turn's last reply has no text), else the text of the model's final
        message, else an empty string.
    """
    handlers, translator = await _run_program(
        react,
        inputs,
        lm,
        emit=emit,
        output_field=output_field,
        input_field=input_field,
        binary=binary,
        pending_skip=pending_skip,
        steer_inbox=steer_inbox,
        code_mode=code_mode,
        todo=todo,
    )
    if handlers.reply is not None:
        return handlers.reply
    return translator.text_reply


async def run_react_program_on_pi(
    react: AgentProgram,
    inputs: dict[str, Any],
    lm: dspy.LM,
    *,
    input_field: str,
    binary: str,
    emit: Callable[[dict[str, Any]], None] | None = None,
    code_mode: CodeMode | None = None,
) -> dict[str, Any] | str:
    """Run a program with several outputs on Pi, by default with nothing streamed to the user.

    Args:
        react: The program.
        inputs: The program's inputs.
        lm: The turn's language model.
        input_field: The input that Pi sends as its first user message.
        binary: The ``pi`` executable.
        emit: Gets the turn's stream events, as a subagent's transcript does;
            ``None`` drops them.
        code_mode: The program's ``run_code`` tool, or ``None`` when code mode is off.

    Returns:
        The accepted ``submit`` outputs, from a forced ``submit`` when the
        model ended in plain text, else the text of the model's final message.
    """
    handlers, translator = await _run_program(
        react,
        inputs,
        lm,
        emit=emit or (lambda _event: None),
        output_field="",
        input_field=input_field,
        binary=binary,
        pending_skip=frozenset(),
        steer_inbox=None,
        code_mode=code_mode,
    )
    if handlers.outputs is not None:
        return handlers.outputs
    return translator.text_reply


async def _run_program(
    react: AgentProgram,
    inputs: dict[str, Any],
    lm: dspy.LM,
    *,
    emit: Callable[[dict[str, Any]], None],
    output_field: str,
    input_field: str,
    binary: str,
    pending_skip: frozenset[str],
    steer_inbox: SteerInbox | None,
    code_mode: CodeMode | None = None,
    todo: TodoState | None = None,
) -> tuple[ReactOnPi, PiEventTranslator]:
    """Drive one program turn on Pi.

    Args:
        react: The program.
        inputs: The program's inputs.
        lm: The turn's language model.
        emit: Sends one stream event.
        output_field: The ``submit`` argument that holds the reply.
        input_field: The input that Pi sends as its first user message.
        binary: The ``pi`` executable.
        pending_skip: Tools that get no ``tool_pending`` row.
        steer_inbox: The turn's steer inbox, or ``None``.
        code_mode: The turn's ``run_code`` tool, or ``None`` when code mode is off.
        todo: The turn's to-do list, or ``None``.

    Returns:
        The turn's handlers and translator, after Pi stops.
    """
    translator = PiEventTranslator(emit, reply_tool=SUBMIT_TOOL, reply_arg=output_field, pending_skip=pending_skip)
    handlers = ReactOnPi(
        react,
        inputs,
        lm,
        translator=translator,
        output_field=output_field,
        steer_inbox=steer_inbox,
        code_mode=code_mode,
        todo=todo,
    )
    prompt: str | None = str(inputs.get(input_field) or "")
    finished = ""
    try:
        while prompt is not None:
            try:
                await run_pi_turn(
                    binary=binary,
                    handlers=handlers,
                    translator=translator,
                    prompt=prompt,
                    extensions=(TOOL_BRIDGE_EXTENSION, *((CODE_MODE_EXTENSION,) if code_mode else ())),
                    image_input=handlers.image_input,
                )
            except Exception:
                # A run for a missing tagged model fails after a finished reply, so that reply is the turn's reply.
                if not finished.strip() or react.owed is None or turn_stopped():
                    raise
                logger.warning("A follow-up run failed; the earlier reply stays", exc_info=True)
                react.owed(False)
                if handlers.outputs is None:
                    translator.keep(finished)
                break
            finished = "" if handlers.dropped_call else translator.text_reply
            prompt = handlers.go_on(translator.text_reply)
            if prompt is not None:
                translator.reopen()
    finally:
        try:
            if code_mode is not None:
                await code_mode.close()
        finally:
            await handlers.early.close()
    # A single output is the final text itself; with several, plain text would
    # leave the other fields empty. A turn that ends with no text has no reply
    # at all, so it also gets the forced submit: some models end a step after
    # thinking only (SKY-1330). So does a turn whose last reply called another
    # tool: its text is a plan, and the text stays the reply only when the
    # forced submit fails (SKY-1165).
    silent = not translator.text_reply.strip()
    if handlers.outputs is None and (len(react.signature.output_fields) > 1 or silent or handlers.dropped_call):
        if handlers.dropped_call:
            # Take the streamed plan off the screen while the forced submit
            # runs; ``text_reply`` keeps it as the fallback reply.
            translator.retract()
        await handlers.force_submit(translator.text_reply)
    return handlers, translator


__all__ = [
    "ModelToolsUnsupportedError",
    "ReactOnPi",
    "output_chunk",
    "run_react_program_on_pi",
    "run_react_turn_on_pi",
    "stop_chunk",
]
