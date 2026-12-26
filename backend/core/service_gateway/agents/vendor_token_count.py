"""Count the tokens of each context part exactly, at the vendor that served the chat (SKY-1333).

``token_count`` shares a turn's input by a local estimate, and stays the
fallback for every case below that does not hold. The vendors here have an
endpoint that counts a request, or a text. One request cannot count its
parts, so this module counts a few variants of the turn's first request and
takes each part as the difference between two of them. An open-weight model
never comes here: its own tokenizer counts it.

The count sends the chat's text out, so this module sends it only when one
person wrote the whole chat. The caller knows who, and an unknown author or a
shared chat counts nothing. A managed turn needs all of these too:

- Skynet has its own count key for the vendor (``*_COUNT_API_KEY``).
- That same vendor served the call that is counted, not another host of the model.
- That person allows every provider in "Model data privacy". The default
  promises that prompts go only to providers that do not keep them, and this
  second, direct route has no such agreement.

A turn on the user's own key at a vendor counts with that key at that vendor.
The vendor already read the same text with the same key, so nothing new goes out.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Collection, Coroutine, Mapping
from functools import partial
from typing import Any, NamedTuple

import httpx

from ...billing.data_policy import data_policy_for
from ...config import settings
from .token_count import text_in_prompt

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages/count_tokens"
OPENAI_URL = "https://api.openai.com/v1/responses/input_tokens"
META_URL = "https://api.meta.ai/v1/responses/input_tokens"
XAI_URL = "https://api.grok.com/v1/tokenize-text"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:countTokens"
_ANTHROPIC_VERSION = "2026-10-21"

# The model id becomes a part of the Gemini URL.
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# The makers of closed models also publish weights. Such a model counts with its own tokenizer, never at an API.
_OPEN_WEIGHTS = re.compile(r"gpt-oss|gemma|muse-glimmer|llama")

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
        field: The response field that holds the count, or the list of the tokens.

    Returns:
        The tokens.
    """
    response = await client.post(url, headers=headers, json=body)
    response.raise_for_status()
    counted = response.json()[field]
    return len(counted) if isinstance(counted, list) else int(counted)


async def _count_anthropic(
    client: httpx.AsyncClient, key: str, model: str, system: str, tools: list[dict], messages: list[dict]
) -> int:
    """Count a request with Anthropic's ``count_tokens``.

    Args:
        client: The HTTP client.
        key: The count key.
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


async def _count_responses(
    url: str,
    client: httpx.AsyncClient,
    key: str,
    model: str,
    system: str,
    tools: list[dict],
    messages: list[dict],
) -> int:
    """Count a request with a ``responses/input_tokens`` endpoint, which OpenAI and Meta have.

    Args:
        url: The vendor's endpoint.
        client: The HTTP client.
        key: The count key.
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
    return await _post(client, url, {"Authorization": f"Bearer {key}"}, body, "input_tokens")


async def _count_xai(
    client: httpx.AsyncClient, key: str, model: str, system: str, tools: list[dict], messages: list[dict]
) -> int:
    """Count a request with xAI's ``tokenize-text``.

    It takes one text and knows no roles or tools, so the chat template is not
    in the count. The check against the provider's total refuses a count that
    is too far off for it.

    Args:
        client: The HTTP client.
        key: The count key.
        model: The model id.
        system: The system text, or ``""``.
        tools: The tool functions.
        messages: The chat messages.

    Returns:
        The tokens.
    """
    texts = [system, *(json.dumps(tool, ensure_ascii=False) for tool in tools)]
    for message in messages:
        texts.append(_text(message.get("content")))
        texts += [f"{name}{arguments}" for _, name, arguments in _calls(message)]
    body = {"model": model, "text": "\n".join(text for text in texts if text)}
    return await _post(client, XAI_URL, {"Authorization": f"Bearer {key}"}, body, "token_ids")


async def _count_gemini(
    client: httpx.AsyncClient, key: str, model: str, system: str, tools: list[dict], messages: list[dict]
) -> int:
    """Count a request with Gemini's ``countTokens``.

    Args:
        client: The HTTP client.
        key: The count key.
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
    "openai": _Vendor("OpenAI", "openai_count_api_key", partial(_count_responses, OPENAI_URL)),
    "google": _Vendor("Google AI Studio", "gemini_count_api_key", _count_gemini),
    "meta": _Vendor("Meta", "meta_count_api_key", partial(_count_responses, META_URL)),
    "x-ai": _Vendor("xAI", "xai_count_api_key", _count_xai),
}

# The LiteLLM prefixes of a direct call to a vendor whose count endpoint is on the host that serves the chat.
# LiteLLM calls Meta and xAI on other hosts than their count endpoints, and a user's key goes to no other host.
OWN_KEY_MAKERS = {"anthropic": "anthropic", "openai": "openai", "gemini": "google"}


def _route(model: str, provider: Any, own_key: str | None) -> tuple[_Vendor, str, str] | None:
    """Find the count endpoint for a call.

    Args:
        model: The turn's model id, with its LiteLLM prefixes.
        provider: The provider that OpenRouter named in the reply, or ``None``.
        own_key: The user's own key when the turn went directly to a vendor with it, or ``None``.

    Returns:
        The vendor, the key and its model id, or ``None`` when Skynet has no
        key or another host served the call.
    """
    if own_key is not None:
        prefix, _, name = model.partition("/")
        vendor = _VENDORS.get(OWN_KEY_MAKERS.get(prefix, ""))
        served = provider is None
    else:
        maker, _, name = model.removeprefix("litellm_proxy/").removeprefix("openrouter/").partition("/")
        name = name.partition(":")[0]
        vendor = _VENDORS.get(maker)
        served = vendor is not None and provider == vendor.provider
    if vendor is None or not served or not _MODEL_ID.fullmatch(name) or _OPEN_WEIGHTS.search(name.lower()):
        return None
    if own_key is not None:
        return vendor, own_key, name
    secret = getattr(settings, vendor.key)
    key = secret.get_secret_value().strip() if secret is not None else ""
    return (vendor, key, name) if key else None


def _without(system: str, text: str) -> str:
    """Remove a text from the system prompt.

    Args:
        system: The system prompt.
        text: The text that a part of the prompt came from.

    Returns:
        The rest of the prompt.

    Raises:
        UncountableRequestError: If the prompt does not hold the text.
    """
    held = text_in_prompt(system, text)
    if held is None:
        raise UncountableRequestError
    return system.replace(held, "", 1)


async def vendor_token_sizes(
    call: Mapping[str, Any],
    *,
    model: str,
    input_tokens: int,
    connector_names: Collection[str],
    skill_texts: Collection[str],
    memory_text: str,
    sole_author: Callable[[], str | None],
    own_key: str | None = None,
) -> dict[str, int] | None:
    """Count each context part of a call at the vendor that served it.

    The caller sets the time limit, and falls back to the local split on any error.

    Args:
        call: The turn's first measured call: its ``messages``, ``tools`` and ``provider``.
        model: The turn's model id.
        input_tokens: The input tokens that the provider reported for the call.
        connector_names: The names of the account's connector tools.
        skill_texts: The texts of the skills in the system prompt.
        memory_text: The user's standing instructions in the system prompt, or ``""``.
        sole_author: Looks up the one person who wrote the chat, whose data policy must
            allow the count, or ``None`` when others wrote in it or that is not known.
        own_key: The user's own key when the turn went directly to a vendor with it. It
            counts at that vendor only, and needs no data policy.

    Returns:
        The tokens of the ``system_prompt``, ``skills``, ``builtin_tools``,
        ``connector_tools`` and ``messages``, and of the ``memory_files`` when
        there is a ``memory_text``; or ``None`` when no vendor may count this call.

    Raises:
        UncountableRequestError: If the request cannot be sent as the model read it.
        CountMismatchError: If the counts do not fit ``input_tokens``.
    """
    route = _route(model, call.get("provider"), own_key)
    if route is None:
        return None
    author = await asyncio.to_thread(sole_author)
    if not author:
        return None
    if own_key is None and await asyncio.to_thread(data_policy_for, author) != "allow":
        return None
    vendor, key, name = route
    messages = [m for m in call.get("messages") or [] if m["role"] != "system"]
    system = "\n".join(_text(m.get("content")) for m in call.get("messages") or [] if m["role"] == "system")
    no_skills = system
    for text in skill_texts:
        # The search takes most of a second in a prompt of a megabyte.
        no_skills = await asyncio.to_thread(_without, no_skills, text)
    bare = await asyncio.to_thread(_without, no_skills, memory_text) if memory_text else no_skills
    tools = [spec["function"] for spec in call.get("tools") or []]
    builtin = [tool for tool in tools if tool["name"] not in connector_names]
    # Each variant adds one part to an earlier one, so equal variants need one request.
    variants = [
        ("", [], _PLACEHOLDER),
        (bare, [], _PLACEHOLDER),
        (no_skills, [], _PLACEHOLDER),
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
    empty, with_bare, with_memory, with_system, with_builtin, with_tools, full = counts
    sizes = {
        "system_prompt": with_bare - empty,
        "skills": with_system - with_memory,
        "builtin_tools": with_builtin - with_system,
        "connector_tools": with_tools - with_builtin,
        "messages": full - with_tools + empty,
    }
    if memory_text:
        sizes["memory_files"] = with_memory - with_bare
    if min(sizes.values()) < 0 or abs(full - input_tokens) > input_tokens * _MAX_GAP:
        raise CountMismatchError
    return sizes
