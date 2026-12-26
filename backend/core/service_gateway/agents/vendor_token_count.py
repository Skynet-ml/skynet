"""Count the tokens of each context part exactly, at the vendor that served the chat (SKY-1333).

``token_count`` shares a turn's input by a local estimate, and stays the
fallback for every case below that does not hold. Anthropic, OpenAI and Google
each have a free endpoint that counts a request. One request cannot count its
parts, so this module counts a few variants of the turn's first request and
takes each part as the difference between two of them.

The count sends the chat's text out, so the caller lets only a managed turn
come here, and this module sends it only when all of these hold:

- Skynet has its own count key for the vendor (``*_COUNT_API_KEY``).
- That same vendor served the call that is counted, not another host of the model.
- One person wrote the whole chat. The caller knows who, and an unknown author
  or a shared chat counts nothing.
- That person allows every provider in "Model data privacy". The default
  promises that prompts go only to providers that do not keep them, and this
  second, direct route has no such agreement.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Collection, Coroutine, Mapping
from typing import Any, NamedTuple

import httpx

from ...billing.data_policy import data_policy_for
from ...config import settings

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages/count_tokens"
OPENAI_URL = "https://api.openai.com/v1/responses/input_tokens"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:countTokens"
_ANTHROPIC_VERSION = "2026-10-21"

# The model id becomes a part of the Gemini URL.
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# The vendors refuse a request with no message, so a variant with no chat holds this one.
_PLACEHOLDER: list[dict[str, Any]] = [{"role": "user", "content": "."}]

# A larger gap means the vendor did not count the prompt that the model read.
_MAX_GAP = 0.01


class UncountableRequestError(Exception):
    """The request holds something that the count cannot send as the model read it."""


class CountMismatchError(Exception):
    """The vendor's counts do not fit the input tokens that the provider reported."""


class _Vendor(NamedTuple):
    """A vendor with a count endpoint.

    Attributes:
        provider: The name OpenRouter gives the vendor's own API.
        key: The setting that holds Skynet's count key.
        count: Counts one request: ``(client, key, model, system, tools, messages)``.
    """

    provider: str
    key: str
    count: Callable[[httpx.AsyncClient, str, str, str, list[dict], list[dict]], Coroutine[Any, Any, int]]


def _text(content: Any) -> str:
    """Read the text of a message.

    Args:
        content: A string, a list of parts, or ``None``.

    Returns:
        The text.

    Raises:
        UncountableRequestError: If a part is not text.
    """
    if content is None or isinstance(content, str):
        return content or ""
    parts = [part if isinstance(part, Mapping) else {} for part in content]
    if any(part.get("type") != "text" for part in parts):
        raise UncountableRequestError
    return "\n".join(str(part.get("text") or "") for part in parts)


def _calls(message: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """Read the tool calls of an assistant message.

    Args:
        message: One LiteLLM chat message.

    Returns:
        The id, name and JSON arguments of each call.
    """
    calls = []
    for call in message.get("tool_calls") or []:
        function = call["function"]
        calls.append((str(call["id"]), str(function["name"]), function.get("arguments") or "{}"))
    return calls


async def _post(client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any], field: str) -> int:
    """Send one count request.

    Args:
        client: The HTTP client.
        url: The vendor's count endpoint.
        headers: The headers with the key.
        body: The request.
        field: The response field that holds the count.

    Returns:
        The tokens.
    """
    response = await client.post(url, headers=headers, json=body)
    response.raise_for_status()
    return int(response.json()[field])


async def _count_anthropic(
    client: httpx.AsyncClient, key: str, model: str, system: str, tools: list[dict], messages: list[dict]
) -> int:
    """Count a request with Anthropic's ``count_tokens``.

    Args:
        client: The HTTP client.
        key: Skynet's count key.
        model: The OpenRouter name of the model.
        system: The system text, or ``""``.
        tools: The tool functions.
        messages: The chat messages.

    Returns:
        The tokens.
    """
    turns: list[dict[str, Any]] = []
    for message in messages:
        text = _text(message.get("content"))
        if message["role"] == "tool":
            blocks = [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": text}]
        else:
            blocks = [{"type": "text", "text": text}] if text.strip() else []
            blocks += [
                {"type": "tool_use", "id": call_id, "name": name, "input": json.loads(arguments)}
                for call_id, name, arguments in _calls(message)
            ]
        role = "assistant" if message["role"] == "assistant" else "user"
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] += blocks
        elif blocks:
            turns.append({"role": role, "content": blocks})
    # Anthropic writes the version of a model with a dash: claude-opus-4.5 is claude-opus-4-5.
    body: dict[str, Any] = {"model": model.replace(".", "-"), "messages": turns}
    if system:
        body["system"] = system
    if tools:
        body["tools"] = [
            {"name": tool["name"], "description": tool.get("description") or "", "input_schema": _parameters(tool)}
            for tool in tools
        ]
    headers = {"x-api-key": key, "anthropic-version": _ANTHROPIC_VERSION}
    return await _post(client, ANTHROPIC_URL, headers, body, "input_tokens")


async def _count_openai(
    client: httpx.AsyncClient, key: str, model: str, system: str, tools: list[dict], messages: list[dict]
) -> int:
    """Count a request with OpenAI's ``responses/input_tokens``.

    Args:
        client: The HTTP client.
        key: Skynet's count key.
        model: The model id.
        system: The system text, or ``""``.
        tools: The tool functions.
        messages: The chat messages.

    Returns:
        The tokens.
    """
    items: list[dict[str, Any]] = []
    for message in messages:
        text = _text(message.get("content"))
        if message["role"] == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"], "output": text})
            continue
        if text:
            items.append({"role": message["role"], "content": text})
        items += [
            {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}
            for call_id, name, arguments in _calls(message)
        ]
    body: dict[str, Any] = {"model": model, "input": items}
    if system:
        body["instructions"] = system
    if tools:
        body["tools"] = [
            {
                "type": "function",
                "name": tool["name"],
                "description": tool.get("description") or "",
                "parameters": _parameters(tool),
                "strict": False,
            }
            for tool in tools
        ]
    return await _post(client, OPENAI_URL, {"Authorization": f"Bearer {key}"}, body, "input_tokens")


async def _count_gemini(
    client: httpx.AsyncClient, key: str, model: str, system: str, tools: list[dict], messages: list[dict]
) -> int:
    """Count a request with Gemini's ``countTokens``.

    Args:
        client: The HTTP client.
        key: Skynet's count key.
        model: The model id.
        system: The system text, or ``""``.
        tools: The tool functions.
        messages: The chat messages.

    Returns:
        The tokens.
    """
    names = {call_id: name for message in messages for call_id, name, _ in _calls(message)}
    contents: list[dict[str, Any]] = []
    for message in messages:
        text = _text(message.get("content"))
        if message["role"] == "tool":
            response = {"name": names[message["tool_call_id"]], "response": {"result": text}}
            parts: list[dict[str, Any]] = [{"functionResponse": response}]
        else:
            parts = [
                *([{"text": text}] if text else []),
                *(
                    {"functionCall": {"name": name, "args": json.loads(arguments)}}
                    for _, name, arguments in _calls(message)
                ),
            ]
        if parts:
            contents.append({"role": "model" if message["role"] == "assistant" else "user", "parts": parts})
    request: dict[str, Any] = {"model": f"models/{model}", "contents": contents}
    if system:
        request["systemInstruction"] = {"parts": [{"text": system}]}
    if tools:
        declarations = [
            {
                "name": tool["name"],
                "description": tool.get("description") or "",
                "parametersJsonSchema": _parameters(tool),
            }
            for tool in tools
        ]
        request["tools"] = [{"functionDeclarations": declarations}]
    url = GEMINI_URL.format(model=model)
    return await _post(client, url, {"x-goog-api-key": key}, {"generateContentRequest": request}, "totalTokens")


def _parameters(tool: Mapping[str, Any]) -> dict[str, Any]:
    """Read the parameter schema of a tool.

    Args:
        tool: The tool function.

    Returns:
        The schema; a tool with none takes an empty object.
    """
    return tool.get("parameters") or {"type": "object", "properties": {}}


# The first segment of an OpenRouter model id names the vendor that made the model.
_VENDORS = {
    "anthropic": _Vendor("Anthropic", "anthropic_count_api_key", _count_anthropic),
    "openai": _Vendor("OpenAI", "openai_count_api_key", _count_openai),
    "google": _Vendor("Google AI Studio", "gemini_count_api_key", _count_gemini),
}


def _route(model: str, provider: Any) -> tuple[_Vendor, str, str] | None:
    """Find the count endpoint for a call.

    Args:
        model: The turn's model id, with its LiteLLM prefixes.
        provider: The provider that OpenRouter named in the reply, or ``None``.

    Returns:
        The vendor, its key and its model id, or ``None`` when Skynet has no
        key or another host served the call.
    """
    maker, _, name = model.removeprefix("litellm_proxy/").removeprefix("openrouter/").partition("/")
    name = name.partition(":")[0]
    vendor = _VENDORS.get(maker)
    if vendor is None or provider != vendor.provider or not _MODEL_ID.fullmatch(name):
        return None
    secret = getattr(settings, vendor.key)
    key = secret.get_secret_value().strip() if secret is not None else ""
    return (vendor, key, name) if key else None


def _without(system: str, text: str) -> str:
    """Remove a text from the system prompt.

    DSPy dedents the instructions and indents them again, so the text's lines
    are there with other white space.

    Args:
        system: The system prompt.
        text: The text that a part of the prompt came from.

    Returns:
        The rest of the prompt.

    Raises:
        UncountableRequestError: If the prompt does not hold the text.
    """
    lines = [re.escape(line.strip()) for line in text.splitlines() if line.strip()]
    rest, found = re.subn(r"\s+".join(lines), "", system, count=1)
    if lines and not found:
        raise UncountableRequestError
    return rest


async def vendor_token_sizes(
    call: Mapping[str, Any],
    *,
    model: str,
    input_tokens: int,
    connector_names: Collection[str],
    skill_texts: Collection[str],
    sole_author: Callable[[], str | None],
) -> dict[str, int] | None:
    """Count each context part of a call at the vendor that served it.

    The caller sets the time limit, and falls back to the local split on any error.

    Args:
        call: The turn's first measured call: its ``messages``, ``tools`` and ``provider``.
        model: The turn's model id.
        input_tokens: The input tokens that the provider reported for the call.
        connector_names: The names of the account's connector tools.
        skill_texts: The texts of the skills in the system prompt.
        sole_author: Looks up the one person who wrote the chat, whose data policy must
            allow the count, or ``None`` when others wrote in it or that is not known.

    Returns:
        The tokens of the ``system_prompt``, ``skills``, ``builtin_tools``,
        ``connector_tools`` and ``messages``, or ``None`` when no vendor may
        count this call.

    Raises:
        UncountableRequestError: If the request cannot be sent as the model read it.
        CountMismatchError: If the counts do not fit ``input_tokens``.
    """
    route = _route(model, call.get("provider"))
    if route is None:
        return None
    author = await asyncio.to_thread(sole_author)
    if not author or await asyncio.to_thread(data_policy_for, author) != "allow":
        return None
    vendor, key, name = route
    messages = [m for m in call.get("messages") or [] if m["role"] != "system"]
    system = "\n".join(_text(m.get("content")) for m in call.get("messages") or [] if m["role"] == "system")
    bare = system
    for text in skill_texts:
        # The search takes most of a second in a prompt of a megabyte.
        bare = await asyncio.to_thread(_without, bare, text)
    tools = [spec["function"] for spec in call.get("tools") or []]
    builtin = [tool for tool in tools if tool["name"] not in connector_names]
    # Each variant adds one part to an earlier one, so equal variants need one request.
    variants = [
        ("", [], _PLACEHOLDER),
        (bare, [], _PLACEHOLDER),
        (system, [], _PLACEHOLDER),
        (system, builtin, _PLACEHOLDER),
        (system, tools, _PLACEHOLDER),
        (system, tools, messages),
    ]
    distinct = [variant for index, variant in enumerate(variants) if variant not in variants[:index]]
    try:
        async with httpx.AsyncClient() as client, asyncio.TaskGroup() as group:
            tasks = [group.create_task(vendor.count(client, key, name, *variant)) for variant in distinct]
    except ExceptionGroup as errors:
        # The log names only the type, and the group's own type says nothing.
        raise errors.exceptions[0] from None
    counts = [tasks[distinct.index(variant)].result() for variant in variants]
    empty, without_skills, with_system, with_builtin, with_tools, full = counts
    sizes = {
        "system_prompt": without_skills - empty,
        "skills": with_system - without_skills,
        "builtin_tools": with_builtin - with_system,
        "connector_tools": with_tools - with_builtin,
        "messages": full - with_tools + empty,
    }
    if min(sizes.values()) < 0 or abs(full - input_tokens) > input_tokens * _MAX_GAP:
        raise CountMismatchError
    return sizes
