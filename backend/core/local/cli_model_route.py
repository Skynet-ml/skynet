"""Answer a box's model calls with the user's own CLI on this computer.

In a local run, the metric and the code under test can call a model from their
box. The box sends the call to the parent, as it does for an API route. This
route answers it with one turn of the run's CLI, with no tools and in an empty
folder. The box gets no sign-in and no key. ``cli_reflection_lm`` answers the
optimizer's own model calls in the same way.

A CLI takes a prompt, not a full API request. A setting that changes the
answer and that a CLI cannot honour is refused by name. A setting that cannot
change what a correct answer is, such as ``max_tokens``, is ignored. A CLI has
no ``temperature`` or ``top_p``, so these are ignored too.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import ValidationError as SchemaMismatchError
from referencing import Registry
from referencing.exceptions import Unresolvable
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..billing.guest_model_proxy import agent_model_matches
from ..billing.model_dispatch import ModelHTTPResult
from ..billing.operation_pricing import ChargePolicy
from ..billing.runtime import CALLER_GONE, BudgetRuntime, CallerGoneError
from ..billing.usage_tags import header_tags
from ..exceptions import ServiceError
from ..models.blackbox import SUBSCRIPTION_MAX_PARALLEL_SESSIONS, CliSetup
from ..models.common import cli_model_name
from ..storage.models import ExecutionOperationModel, ExecutionUsageEvidenceModel
from .run_clis import setup_switches

logger = logging.getLogger(__name__)

CHAT_PATH = "/chat/completions"
RESPONSES_PATH = "/responses"
MESSAGES_PATH = "/messages"
_SLOT_POLL_SECONDS = 0.25
_JSON_ATTEMPTS = 2
_EFFORT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_FENCE = re.compile(r"\A```[A-Za-z]*\n(.*)\n```\Z", re.DOTALL)
# Without a system text, a coding CLI answers as a coding agent. A model API does not.
_PLAIN_SYSTEM = "You are a helpful assistant. Answer the message directly."

# A CLI has no sampling settings, so every path ignores them.
_IGNORED = frozenset({"temperature", "top_p"})
# The settings that this module reads, or that do not change what a correct answer is.
_READ_OR_HARMLESS = {
    CHAT_PATH: frozenset(
        {
            "model",
            "messages",
            "stream",
            "stream_options",
            "response_format",
            "reasoning_effort",
            "reasoning",
            "max_tokens",
            "max_completion_tokens",
            "metadata",
            "parallel_tool_calls",
            "prompt_cache_key",
            "prompt_cache_retention",
            "safety_identifier",
            "service_tier",
            "store",
            "usage",
            "user",
        }
    ),
    RESPONSES_PATH: frozenset(
        {
            "model",
            "input",
            "instructions",
            "stream",
            "stream_options",
            "text",
            "reasoning",
            "max_output_tokens",
            "metadata",
            "parallel_tool_calls",
            "prompt_cache_key",
            "prompt_cache_retention",
            "safety_identifier",
            "service_tier",
            "store",
            "user",
        }
    ),
    MESSAGES_PATH: frozenset(
        {
            "model",
            "messages",
            "system",
            "stream",
            "output_config",
            "max_tokens",
            "metadata",
            "service_tier",
        }
    ),
}
# The values that ask for what a CLI does anyway. Any other value of these, and any other setting, is refused.
_NEUTRAL: dict[str, tuple[Any, ...]] = {
    "n": (1,),
    "logprobs": (False,),
    "top_logprobs": (0,),
    "presence_penalty": (0,),
    "frequency_penalty": (0,),
    "logit_bias": ({},),
    "stop": ([],),
    "stop_sequences": ([],),
    "tools": ([],),
    "functions": ([],),
    "tool_choice": ("none", "auto", {"type": "none"}, {"type": "auto"}),
    "function_call": ("none", "auto"),
    "modalities": (["text"],),
    "verbosity": ("medium",),
    "thinking": ({"type": "disabled"}, {"type": "adaptive"}),
    "include": ([], ["reasoning.encrypted_content"]),
    "truncation": ("disabled", "auto"),
    "background": (False,),
}


class CliReply(Protocol):
    """What one CLI turn gives back."""

    @property
    def text(self) -> str:
        """Return the final answer."""
        ...

    @property
    def usage(self) -> Mapping[str, Any] | None:
        """Return the token counts, or ``None`` when the CLI reports none."""
        ...

    @property
    def model(self) -> str | None:
        """Return the model that the CLI ran, when it names one."""
        ...

    @property
    def error(self) -> str | None:
        """Return why the turn has no answer, in words for the user."""
        ...


class RefusedError(Exception):
    """A request that a CLI cannot answer as asked."""

    def __init__(self, param: str | None, message: str, code: str = "unsupported_parameter", status: int = 400) -> None:
        """Hold what the box's client reads.

        Args:
            param: The setting that the CLI cannot honour, or ``None``.
            message: The reason, for the author of the metric.
            code: The stable error code.
            status: The HTTP status; the clients do not retry a 4xx.
        """
        super().__init__(message)
        self.param = param
        self.code = code
        self.status = status


@dataclass(frozen=True)
class CliRequest:
    """One model request, as a CLI can take it."""

    system: str
    prompt: str
    effort: str | None = None
    stream: bool = False
    include_usage: bool = False
    # ``True`` for any JSON object, a dict for a JSON schema, ``None`` for free text.
    json_schema: dict[str, Any] | bool | None = None


def _unsupported(param: str) -> RefusedError:
    """Return the refusal of one setting.

    Args:
        param: The setting's name in the request.

    Returns:
        The refusal.
    """
    return RefusedError(
        param,
        f"Your CLI answers this run's model calls, and it cannot honour '{param}'. Remove '{param}' from the call, "
        "or choose an API model for the metric.",
    )


def _refuse_unsupported(path: str, body: Mapping[str, Any]) -> None:
    """Refuse a request with a setting that would be dropped and that changes the answer.

    Args:
        path: The API path.
        body: The request.

    Raises:
        RefusedError: When a setting is not honoured.
    """
    for name, value in body.items():
        if value is None or name in _IGNORED or name in _READ_OR_HARMLESS[path] or value in _NEUTRAL.get(name, ()):
            continue
        raise _unsupported(name)


def _text(content: object, where: str) -> str:
    """Return the text of a message's content.

    Args:
        content: A string, or a list of content parts.
        where: The name of the field, for a refusal.

    Returns:
        The joined text.

    Raises:
        RefusedError: When a part is not text, such as an image, a file or a tool result.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise RefusedError(where, f"'{where}' must be text or a list of text parts.", "invalid_value")
    texts = []
    for part in content:
        if isinstance(part, str):
            texts.append(part)
            continue
        kind = part.get("type") if isinstance(part, Mapping) else None
        if kind not in ("text", "input_text", "output_text") or not isinstance(part.get("text"), str):
            raise _unsupported(f"{where}: {kind or 'unknown'}")
        texts.append(part["text"])
    return "\n".join(texts)


def _conversation(messages: object, where: str) -> tuple[list[str], str]:
    """Split messages into the system texts and one prompt.

    Args:
        messages: The request's messages.
        where: The name of the field, for a refusal.

    Returns:
        The system texts, and the prompt with the earlier turns.

    Raises:
        RefusedError: When a message is not plain text of a known role, or the last one is not the user's.
    """
    if not isinstance(messages, list) or not messages:
        raise RefusedError(where, f"'{where}' must be a list with at least one message.", "invalid_value")
    system: list[str] = []
    turns: list[tuple[str, str]] = []
    for message in messages:
        if not isinstance(message, Mapping):
            raise RefusedError(where, f"Each item of '{where}' must be a message.", "invalid_value")
        role = message.get("role")
        if message.get("type") not in (None, "message") or role not in ("system", "developer", "user", "assistant"):
            raise _unsupported(f"{where}: {message.get('type') or role}")
        for calls in ("tool_calls", "function_call"):
            if message.get(calls):
                raise _unsupported(f"{where}: {calls}")
        text = _text(message.get("content"), where)
        if role in ("system", "developer"):
            system.append(text)
        else:
            turns.append((str(role), text))
    if not turns or turns[-1][0] != "user":
        raise RefusedError(where, f"The last message of '{where}' must be from the user.")
    if len(turns) == 1:
        return system, turns[0][1]
    # JSON keeps the turns apart also when a message holds text that looks like a role header.
    history = json.dumps([{"role": role, "content": text} for role, text in turns[:-1]], ensure_ascii=False, indent=1)
    return system, (
        f"These are the earlier messages of our conversation, as JSON:\n{history}\n\n"
        f"Reply to my next message only:\n{turns[-1][1]}"
    )


def _effort(value: object, param: str) -> str | None:
    """Return a request's effort level.

    Args:
        value: The raw level.
        param: The setting's name, for a refusal.

    Returns:
        The level, or ``None`` for the CLI's default.

    Raises:
        RefusedError: When the level is not a plain word, so it could read as a CLI flag.
    """
    if value is None:
        return None
    if not isinstance(value, str) or not _EFFORT.fullmatch(value):
        raise RefusedError(param, f"'{param}' must be an effort level, such as low or high.", "invalid_value")
    return value


def _reasoning(value: object) -> str | None:
    """Return the effort of a ``reasoning`` object.

    Args:
        value: The raw object.

    Returns:
        The level, or ``None`` for the CLI's default.

    Raises:
        RefusedError: When the object sets more than an effort and what to show of the reasoning.
    """
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise RefusedError("reasoning", "'reasoning' must be an object.", "invalid_value")
    for name, setting in value.items():
        if setting is not None and name not in ("effort", "summary", "generate_summary", "exclude"):
            raise _unsupported(f"reasoning.{name}")
    return _effort(value.get("effort"), "reasoning.effort")


def _check_patterns(schema: object, param: str) -> None:
    """Refuse a schema with a regular expression.

    The box's code can be a candidate version. A slow expression would hold the worker process, not only the box.

    Args:
        schema: The schema, or a part of it.
        param: The setting's name, for a refusal.

    Raises:
        RefusedError: When a part has a pattern.
    """
    if isinstance(schema, Mapping):
        if isinstance(schema.get("pattern"), str) or "patternProperties" in schema:
            raise _unsupported(f"{param}: pattern")
        for value in schema.values():
            _check_patterns(value, param)
    elif isinstance(schema, list):
        for value in schema:
            _check_patterns(value, param)


def _json_format(value: object, param: str) -> dict[str, Any] | bool | None:
    """Return the JSON shape that a request asks for.

    Args:
        value: The raw format, in the form of any of the three APIs.
        param: The setting's name, for a refusal.

    Returns:
        ``None`` for free text, ``True`` for any JSON object, or the JSON schema.

    Raises:
        RefusedError: When the format is unknown or the schema is not valid.
    """
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise RefusedError(param, f"'{param}' must be an object.", "invalid_value")
    kind = value.get("type")
    if kind == "text":
        return None
    if kind == "json_object":
        return True
    if kind != "json_schema":
        raise _unsupported(f"{param}: {kind}")
    holder = value["json_schema"] if isinstance(value.get("json_schema"), Mapping) else value
    schema = holder.get("schema")
    if not isinstance(schema, dict):
        raise RefusedError(param, f"'{param}' has no JSON schema.", "invalid_value")
    try:
        _check_patterns(schema, param)
        Draft202012Validator.check_schema(schema)
    except (SchemaError, RecursionError) as error:
        raise RefusedError(param, f"The JSON schema of '{param}' is not valid.", "invalid_value") from error
    return schema


def read_request(path: str, body: Mapping[str, Any]) -> CliRequest:
    """Turn one API request into what a CLI can take.

    Args:
        path: The API path.
        body: The request.

    Returns:
        The CLI request.

    Raises:
        RefusedError: When the path is unknown or a CLI cannot honour the request.
    """
    if path not in _READ_OR_HARMLESS:
        raise RefusedError(None, f"Your CLI cannot answer {path}. Use chat completions, responses or messages.")
    _refuse_unsupported(path, body)
    effort: str | None
    if path == CHAT_PATH:
        system, prompt = _conversation(body.get("messages"), "messages")
        effort = _effort(body.get("reasoning_effort"), "reasoning_effort") or _reasoning(body.get("reasoning"))
        shape = _json_format(body.get("response_format"), "response_format")
    elif path == RESPONSES_PATH:
        raw = body.get("input")
        system, prompt = _conversation([{"role": "user", "content": raw}] if isinstance(raw, str) else raw, "input")
        system.insert(0, _text(body.get("instructions"), "instructions"))
        effort = _reasoning(body.get("reasoning"))
        text = body.get("text") or {}
        if not isinstance(text, Mapping):
            raise RefusedError("text", "'text' must be an object.", "invalid_value")
        for name, value in text.items():
            if name != "format" and value is not None and value not in _NEUTRAL.get(name, ()):
                raise _unsupported(f"text.{name}")
        shape = _json_format(text.get("format"), "text.format")
    else:
        system, prompt = _conversation(body.get("messages"), "messages")
        system.insert(0, _text(body.get("system"), "system"))
        output = body.get("output_config") or {}
        if not isinstance(output, Mapping):
            raise RefusedError("output_config", "'output_config' must be an object.", "invalid_value")
        for name, value in output.items():
            if name not in ("effort", "format") and value is not None:
                raise _unsupported(f"output_config.{name}")
        effort = _effort(output.get("effort"), "output_config.effort")
        shape = _json_format(output.get("format"), "output_config.format")
    if shape is not None:
        prompt = f"{prompt}\n\n{_json_instructions(shape)}"
    options = body.get("stream_options")
    return CliRequest(
        system="\n\n".join(part for part in system if part.strip()) or _PLAIN_SYSTEM,
        prompt=prompt,
        effort=effort,
        stream=bool(body.get("stream")),
        include_usage=isinstance(options, Mapping) and bool(options.get("include_usage")),
        json_schema=shape,
    )


def _json_instructions(shape: dict[str, Any] | bool) -> str:
    """Return the text that asks a CLI for JSON.

    Args:
        shape: ``True`` for any object, or the JSON schema.

    Returns:
        The instructions.
    """
    rule = "Reply with one valid JSON value and nothing else. Do not use a code fence."
    if isinstance(shape, dict):
        return f"{rule} It must match this JSON schema:\n{json.dumps(shape, ensure_ascii=False)}"
    return f"{rule} It must be a JSON object."


def _not_a_number(name: str) -> None:
    """Refuse ``NaN`` and ``Infinity``, which Python reads but JSON does not have.

    Args:
        name: The constant.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f"{name} is not JSON.")


def read_json(text: str, shape: dict[str, Any] | bool) -> tuple[str, str | None]:
    """Check a JSON answer.

    Args:
        text: The CLI's answer.
        shape: ``True`` for any object, or the JSON schema.

    Returns:
        The JSON text without a code fence, and what is wrong with it, or ``None`` when it is right.
    """
    text = text.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text, parse_constant=_not_a_number)
        if isinstance(shape, dict):
            # An explicit empty registry: without it the library downloads a remote ``$ref`` from this computer.
            Draft202012Validator(shape, registry=Registry()).validate(value)
        elif not isinstance(value, dict):
            return text, "The answer is not a JSON object."
    except SchemaMismatchError as error:
        return text, f"The answer does not match the JSON schema: {error.message[:500]}"
    except Unresolvable:
        return text, "The JSON schema has a reference that does not resolve."
    except RecursionError:
        return text, "The JSON is too deep."
    except ValueError as error:
        return text, f"The answer is not valid JSON: {error}"
    return text, None


def _counts(usage: Mapping[str, Any] | None) -> tuple[int, int]:
    """Return a turn's token counts.

    Args:
        usage: The counts of the CLI, or ``None``.

    Returns:
        The input tokens and the output tokens; zero for a count that the CLI does not report.
    """
    found = usage or {}
    return int(found.get("prompt_tokens") or 0), int(found.get("completion_tokens") or 0)


def _sse(events: Sequence[tuple[str | None, Mapping[str, Any] | str]]) -> ModelHTTPResult:
    """Write a whole event stream.

    Args:
        events: Each event's name, if its API names events, and its data.

    Returns:
        The stream as one body, which is how the mailbox carries an API route's stream too.
    """
    lines = []
    for name, data in events:
        head = f"event: {name}\n" if name else ""
        lines.append(f"{head}data: {data if isinstance(data, str) else json.dumps(data)}\n\n")
    return ModelHTTPResult(200, "text/event-stream", "".join(lines).encode())


def _json_result(document: Mapping[str, Any], status: int = 200) -> ModelHTTPResult:
    """Write one JSON document.

    Args:
        document: The document.
        status: The HTTP status.

    Returns:
        The response.
    """
    return ModelHTTPResult(status, "application/json", json.dumps(document).encode())


def _chat_result(request: CliRequest, model: str, text: str, tokens: tuple[int, int]) -> ModelHTTPResult:
    """Write a chat completions answer.

    Args:
        request: The request.
        model: The run's model name.
        text: The answer.
        tokens: The input and output tokens.

    Returns:
        The document, or its stream.
    """
    base = {"id": f"chatcmpl-{uuid4().hex}", "created": int(time.time()), "model": model}
    usage = {"prompt_tokens": tokens[0], "completion_tokens": tokens[1], "total_tokens": sum(tokens)}
    if not request.stream:
        message = {"role": "assistant", "content": text, "refusal": None}
        choice = {"index": 0, "message": message, "logprobs": None, "finish_reason": "stop"}
        return _json_result({**base, "object": "chat.completion", "choices": [choice], "usage": usage})
    chunk = {**base, "object": "chat.completion.chunk"}
    events: list[tuple[str | None, Mapping[str, Any] | str]] = [
        (None, {**chunk, "choices": [{"index": 0, "delta": delta, "logprobs": None, "finish_reason": reason}]})
        for delta, reason in (({"role": "assistant", "content": text}, None), ({}, "stop"))
    ]
    if request.include_usage:
        events.append((None, {**chunk, "choices": [], "usage": usage}))
    return _sse([*events, (None, "[DONE]")])


def _responses_result(request: CliRequest, model: str, text: str, tokens: tuple[int, int]) -> ModelHTTPResult:
    """Write a Responses answer.

    Args:
        request: The request.
        model: The run's model name.
        text: The answer.
        tokens: The input and output tokens.

    Returns:
        The document, or its stream.
    """
    item_id = f"msg_{uuid4().hex}"
    part = {"type": "output_text", "text": text, "annotations": []}
    empty_part = {**part, "text": ""}
    item = {"id": item_id, "type": "message", "role": "assistant", "status": "completed", "content": [part]}
    done = {
        "id": f"resp_{uuid4().hex}",
        "object": "response",
        "created_at": int(time.time()),
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "instructions": None,
        "metadata": {},
        "model": model,
        "output": [item],
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": tokens[0],
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": tokens[1],
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": sum(tokens),
        },
    }
    if not request.stream:
        return _json_result(done)
    started = {**done, "status": "in_progress", "output": [], "usage": None}
    at_item = {"output_index": 0}
    at_part = {"item_id": item_id, "output_index": 0, "content_index": 0}
    steps: list[tuple[str, dict[str, Any]]] = [
        ("response.created", {"response": started}),
        ("response.in_progress", {"response": started}),
        ("response.output_item.added", {**at_item, "item": {**item, "status": "in_progress", "content": []}}),
        ("response.content_part.added", {**at_part, "part": empty_part}),
        ("response.output_text.delta", {**at_part, "delta": text, "logprobs": []}),
        ("response.output_text.done", {**at_part, "text": text, "logprobs": []}),
        ("response.content_part.done", {**at_part, "part": part}),
        ("response.output_item.done", {**at_item, "item": item}),
        ("response.completed", {"response": done}),
    ]
    return _sse([(name, {"type": name, "sequence_number": at, **data}) for at, (name, data) in enumerate(steps)])


def _messages_result(request: CliRequest, model: str, text: str, tokens: tuple[int, int]) -> ModelHTTPResult:
    """Write a Messages answer.

    Args:
        request: The request.
        model: The run's model name.
        text: The answer.
        tokens: The input and output tokens.

    Returns:
        The document, or its stream.
    """
    usage = {"input_tokens": tokens[0], "output_tokens": tokens[1]}
    done = {
        "id": f"msg_{uuid4().hex}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": usage,
    }
    if not request.stream:
        return _json_result(done)
    started = {**done, "content": [], "stop_reason": None, "usage": {**usage, "output_tokens": 0}}
    steps: list[tuple[str, dict[str, Any]]] = [
        ("message_start", {"message": started}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"index": 0}),
        (
            "message_delta",
            {"delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": tokens[1]}},
        ),
        ("message_stop", {}),
    ]
    return _sse([(name, {"type": name, **data}) for name, data in steps])


_WRITERS = {CHAT_PATH: _chat_result, RESPONSES_PATH: _responses_result, MESSAGES_PATH: _messages_result}


def _refusal_result(path: str, error: RefusedError) -> ModelHTTPResult:
    """Write a refusal in the form of the caller's API.

    Args:
        path: The API path.
        error: The refusal.

    Returns:
        The error response.
    """
    detail = {"message": str(error), "type": "invalid_request_error", "param": error.param, "code": error.code}
    outer = {"type": "error"} if path == MESSAGES_PATH else {}
    return _json_result({**outer, "error": detail}, error.status)


@contextmanager
def _slot(cli: str, check: Callable[[], None]) -> Generator[None]:
    """Hold one of a CLI's slots for one turn.

    File locks share the slots between the worker, which answers the metric, and the process that runs the engine.
    The system frees the lock of a process that dies. The agent steps have their own limit of the same size: a metric
    call that waits behind a long agent step would pass the metric's time limit.

    Args:
        cli: The CLI's chat provider id.
        check: Raises when nobody waits for the answer any more.

    Yields:
        Nothing, while the slot is held.
    """
    folder = Path(tempfile.gettempdir()) / f"skynet-cli-slots-{os.getuid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    name = hashlib.sha256(cli.encode()).hexdigest()[:16]
    held = None
    try:
        while held is None:
            check()
            for number in range(SUBSCRIPTION_MAX_PARALLEL_SESSIONS.get(cli, 1)):
                file = (folder / f"{name}-{number}").open("a")
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    file.close()
                    continue
                held = file
                break
            else:
                time.sleep(_SLOT_POLL_SECONDS)
        yield
    finally:
        if held is not None:
            held.close()


def _run_turn(
    turn: Callable[..., CliReply],
    cli: str,
    model: str | None,
    prompt: str,
    *,
    system: str,
    effort: str | None,
    timeout_seconds: float,
    cancel: threading.Event,
    check: Callable[[], None],
    record: Callable[[Mapping[str, Any]], None],
) -> CliReply:
    """Run one plain CLI turn in a slot and record its usage.

    Args:
        turn: Runs one CLI turn.
        cli: The CLI's chat provider id.
        model: The CLI's model id, or ``None`` for its default model.
        prompt: The turn's prompt.
        system: The system text.
        effort: The effort level, or ``None`` for the CLI's default.
        timeout_seconds: The longest time of the turn.
        cancel: Ends the running turn when it is set.
        check: Raises when nobody waits for the answer any more.
        record: Receives the turn's status, model, usage and time.

    Returns:
        The CLI's reply, always with an answer.

    Raises:
        ServiceError: When the CLI gives no answer, such as at a usage limit or with no sign-in.
    """
    # The user's own instructions or skills would change the answer, so each part that the CLI can leave out is out.
    can = setup_switches(cli)
    setup = CliSetup(
        instructions=not can.instructions, skills=not can.skills, hooks=not can.hooks, mcp_servers=not can.mcp_servers
    )
    with _slot(cli, check), tempfile.TemporaryDirectory(prefix="cli-model-") as folder:
        started = time.monotonic()
        reply = turn(
            cli,
            model,
            prompt,
            system=system,
            effort=effort,
            workdir=folder,
            tools=False,
            setup=setup,
            timeout=timeout_seconds,
            cancel=cancel,
        )
        seconds = time.monotonic() - started
    record(
        {
            "status": "error" if reply.error else "ok",
            "model": reply.model or cli_model_name(cli, model),
            "usage": dict(reply.usage or {}),
            "latency_ms": int(seconds * 1000),
        }
    )
    check()
    if reply.error or not reply.text.strip():
        raise ServiceError(f"Your CLI ({cli}) did not answer a model call. {reply.error or 'It gave an empty answer.'}")
    return reply


def _stop_if_gone(cancel: threading.Event) -> None:
    """Leave when nobody reads the answer any more.

    Args:
        cancel: Set when the box's command ended or the gateway closed.

    Raises:
        CallerGoneError: When it is set.
    """
    if cancel.is_set():
        raise CallerGoneError("The run no longer needs this model call.")


class _EitherEvent(threading.Event):
    """An event that is also set when one of two other events is set, so one turn can end for either reason."""

    def __init__(self, first: threading.Event, second: threading.Event) -> None:
        """Watch two events.

        Args:
            first: One event.
            second: The other event.
        """
        super().__init__()
        self._watched = (first, second)

    def is_set(self) -> bool:
        """Report whether this event or a watched event is set.

        Returns:
            True after any of them is set.
        """
        return super().is_set() or any(event.is_set() for event in self._watched)

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until this event or a watched event is set.

        Args:
            timeout: The longest wait in seconds, or ``None`` for no limit.

        Returns:
            Whether an event is set.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            left = _SLOT_POLL_SECONDS if deadline is None else min(_SLOT_POLL_SECONDS, deadline - time.monotonic())
            if left <= 0:
                return False
            super().wait(left)
        return True


class CliModelRoute:
    """The scoped model route of a run whose metric model is the user's CLI.

    The gateway calls it as it calls an API route's dispatcher. No call reserves money.
    """

    embeddings = False
    role = "judge"
    policy = ChargePolicy("subscription_model")

    def __init__(
        self,
        *,
        cli: str,
        model: str | None,
        turn: Callable[..., CliReply],
        timeout_seconds: float,
        runtime: BudgetRuntime | None,
    ) -> None:
        """Bind the route to one CLI and model.

        Args:
            cli: The CLI's chat provider id.
            model: The CLI's model id, or ``None`` for its default model.
            turn: Runs one CLI turn, as ``core.local.cli_turn_runner.run_turn``.
            timeout_seconds: The longest time of one turn.
            runtime: The run's budget context, which holds the usage records; ``None`` records nothing.
        """
        self.model = cli_model_name(cli, model)
        self._cli = cli
        self._cli_model = model
        self._turn = turn
        self._timeout_seconds = timeout_seconds
        self._runtime = runtime
        self._closed = threading.Event()

    def stop_batch(self) -> None:
        """End the running and waiting calls; the gateway calls this on each route when it closes."""
        self._closed.set()

    def dispatch(
        self,
        path: str,
        body: Mapping[str, Any],
        *,
        operation_key: str | None = None,
        protocol_headers: Mapping[str, str] | None = None,
    ) -> ModelHTTPResult:
        """Answer one model request with the CLI.

        Args:
            path: The API path, without ``/v1``.
            body: The request.
            operation_key: The call's stable key, for its usage record.
            protocol_headers: The request's headers, which hold the usage tags.

        Returns:
            The answer in the caller's API form, or a refusal that names the setting.

        Raises:
            CallerGoneError: When the run stopped or the box's command ended.
            ServiceError: When the CLI gives no answer, such as at a usage limit or with no sign-in.
        """
        try:
            if not agent_model_matches(body.get("model"), self.model):
                raise RefusedError(
                    "model",
                    f"This run's metric model is {self.model}. The call names another model.",
                    "model_not_allowed",
                )
            request = read_request(path, body)
            text, tokens = self._answer(request, operation_key or uuid4().hex, header_tags(protocol_headers))
        except RefusedError as error:
            return _refusal_result(path, error)
        return _WRITERS[path](request, self.model, text, tokens)

    def _answer(self, request: CliRequest, call_key: str, tags: Mapping[str, str]) -> tuple[str, tuple[int, int]]:
        """Get the answer, with one more turn when the JSON is wrong.

        Args:
            request: The request.
            call_key: The call's stable key.
            tags: The call's usage tags.

        Returns:
            The text, and the input and output tokens of all turns.

        Raises:
            RefusedError: When the second answer is not the asked JSON either.
        """
        prompt = request.prompt
        used = (0, 0)
        problem = None
        for attempt in range(_JSON_ATTEMPTS):
            reply = self._run(request, prompt, f"{call_key}:{attempt}", tags)
            counts = _counts(reply.usage)
            used = (used[0] + counts[0], used[1] + counts[1])
            if request.json_schema is None:
                return reply.text, used
            text, problem = read_json(reply.text, request.json_schema)
            if problem is None:
                return text, used
            prompt = f"{request.prompt}\n\nYour last answer was refused. {problem}\nYour last answer:\n{reply.text}"
        raise RefusedError(None, f"Your CLI did not give the asked JSON. {problem}", "invalid_json_output", 422)

    def _run(self, request: CliRequest, prompt: str, call_key: str, tags: Mapping[str, str]) -> CliReply:
        """Run one CLI turn in its slot and record its usage.

        Args:
            request: The request.
            prompt: The turn's prompt.
            call_key: The turn's stable key.
            tags: The call's usage tags.

        Returns:
            The CLI's reply, always with an answer.

        Raises:
            CallerGoneError: When the run stopped or the box's command ended.
            ServiceError: When the CLI gives no answer.
        """
        gone = CALLER_GONE.get()
        # The gateway can close before the box's command ends, so a running turn watches both.
        cancel = self._closed if gone is None else _EitherEvent(gone, self._closed)
        return _run_turn(
            self._turn,
            self._cli,
            self._cli_model,
            prompt,
            system=request.system,
            effort=request.effort,
            timeout_seconds=self._timeout_seconds,
            cancel=cancel,
            check=lambda: _stop_if_gone(cancel),
            record=lambda evidence: self._record(call_key, {**evidence, "tags": dict(tags)}),
        )

    def _record(self, call_key: str, evidence: Mapping[str, Any]) -> None:
        """Write one turn as a settled zero-cent operation, as the proposer's CLI calls are; a failure only logs.

        Args:
            call_key: The turn's stable key.
            evidence: The turn's status, model, usage, time and tags.
        """
        runtime = self._runtime
        if runtime is None:
            return
        digest = hashlib.sha256(call_key.encode()).hexdigest()
        document = {"source": "metric_cli", "cli": self._cli, **evidence}
        now = datetime.now(UTC)
        operation_id = str(uuid4())
        try:
            with Session(runtime.service.engine) as session, session.begin():
                session.add(
                    ExecutionOperationModel(
                        id=operation_id,
                        budget_id=runtime.budget_id,
                        operation_key=f"cli-call:{digest}",
                        attempt=0,
                        generation=runtime.generation,
                        phase=runtime.phase,
                        cost_kind="model",
                        role=self.role,
                        request_fingerprint=digest,
                        admission_fingerprint=digest,
                        price_snapshot={"version": "subscription-cli-v1", "policy": {"kind": self.policy.kind}},
                        state="settled",
                        max_units=0,
                        max_wallet_units=0,
                        actual_units=0,
                        actual_wallet_units=0,
                        created_at=now,
                        dispatched_at=now,
                        updated_at=now,
                    )
                )
                session.flush()
                session.add(
                    ExecutionUsageEvidenceModel(
                        id=str(uuid4()),
                        operation_id=operation_id,
                        evidence_key="cli-call",
                        fingerprint=hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest(),
                        actual_units=0,
                        actual_wallet_units=0,
                        billed_cents=0,
                        final=True,
                        issue=None,
                        evidence=document,
                        created_at=now,
                    )
                )
        except IntegrityError:
            # The box's client sent the same attempt again; the first turn's row stays.
            logger.info("A %s CLI call of the metric already has a usage row.", self._cli)
        except Exception:
            logger.warning("A %s CLI call of the metric was not recorded.", self._cli, exc_info=True)


class CliReflectionCaller:
    """The optimizer's model, answered by the user's own CLI; the engines call it as they call the API model."""

    # GEPA's cost stopper reads it. The user's own plan pays, so a call costs the run nothing.
    total_cost = 0.0

    def __init__(
        self,
        *,
        cli: str,
        model: str | None,
        effort: str | None,
        turn: Callable[..., CliReply],
        timeout_seconds: float,
        cancel: threading.Event | None,
        record: Callable[[str, Mapping[str, Any]], None] | None,
    ) -> None:
        """Bind the caller to the proposer's CLI; ``cli_reflection_lm`` describes the arguments.

        Args:
            cli: The CLI's chat provider id.
            model: The CLI's model id, or ``None``.
            effort: The effort level, or ``None``.
            turn: Runs one CLI turn.
            timeout_seconds: The longest time of one turn.
            cancel: The run's Stop, or ``None``.
            record: Writes a usage row, or ``None``.
        """
        self.model = cli_model_name(cli, model)
        self.durations_ms: list[float] = []
        # An engine can catch the error of one call and go on, so the run reads the last call's error here.
        self.failure: ServiceError | None = None
        self._cli = cli
        self._cli_model = model
        self._effort = effort
        self._turn = turn
        self._timeout_seconds = timeout_seconds
        self._cancel = cancel or threading.Event()
        self._write = record

    def __call__(self, prompt: str | list[dict[str, Any]]) -> str:
        """Answer one call of the optimizer and record its duration.

        Args:
            prompt: Text, or chat messages with text only.

        Returns:
            The CLI's answer, never empty.

        Raises:
            CallerGoneError: When the run stopped.
            ServiceError: When the CLI gives no answer, or the messages hold an image, which a CLI turn cannot take.
        """
        started = time.monotonic()
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        try:
            system, text = _conversation(messages, "messages")
            reply = _run_turn(
                self._turn,
                self._cli,
                self._cli_model,
                text,
                system="\n\n".join(part for part in system if part.strip()) or _PLAIN_SYSTEM,
                effort=self._effort,
                timeout_seconds=self._timeout_seconds,
                cancel=self._cancel,
                check=self._stop_if_cancelled,
                record=self._record,
            )
        except RefusedError as error:
            self.failure = ServiceError(f"Your CLI ({self._cli}) cannot take this optimizer call. {error}")
            raise self.failure from error
        except ServiceError as error:
            self.failure = error
            raise
        finally:
            self.durations_ms.append((time.monotonic() - started) * 1000.0)
        self.failure = None
        return reply.text

    def _stop_if_cancelled(self) -> None:
        """Leave when the run stopped.

        Raises:
            CallerGoneError: When the run stopped.
        """
        if self._cancel.is_set():
            raise CallerGoneError("The run stopped before its CLI answered.")

    def _record(self, evidence: Mapping[str, Any]) -> None:
        """Write one turn's usage row, when the run has a recorder.

        Args:
            evidence: The turn's status, model, usage and time.
        """
        if self._write is not None:
            self._write(uuid4().hex, evidence)


def cli_reflection_lm(
    *,
    cli: str,
    model: str | None,
    effort: str | None,
    turn: Callable[..., CliReply],
    timeout_seconds: float,
    cancel: threading.Event | None = None,
    record: Callable[[str, Mapping[str, Any]], None] | None = None,
) -> tuple[CliReflectionCaller, list[float]]:
    """Return the optimizer's model for a local run with no API model, in the shape of ``_reflection_caller``.

    A replay needs nothing here: the engine loop answers a committed model step without this call.

    Args:
        cli: The proposer's ``subscription_cli``.
        model: The proposer's ``subscription_model``.
        effort: The proposer's ``subscription_effort``.
        turn: ``core.local.cli_turn_runner.run_turn``.
        timeout_seconds: The longest time of one turn.
        cancel: The run's Stop; it ends a running turn.
        record: The recorder of ``core.worker.loop_host.cli_call_recorder``, or ``None`` to record nothing.

    Returns:
        The callable, and the list that its durations (ms) go into. Read ``failure`` on the callable when the engine
        ends: it holds the error of the last call, or ``None``.
    """
    caller = CliReflectionCaller(
        cli=cli,
        model=model,
        effort=effort,
        turn=turn,
        timeout_seconds=timeout_seconds,
        cancel=cancel,
        record=record,
    )
    return caller, caller.durations_ms
