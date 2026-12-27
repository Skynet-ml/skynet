"""Shared streaming and error helpers for Skynet's ReAct agents.

The generalist agent, the docs agent and the Pi bridge build on these
pieces: the reasoning-token extractor, the native ``submit`` argument
extractor, the error formatting for a failed turn and the reply-language
lookup.
"""

from __future__ import annotations

import io
import logging
import re

import dspy
import jiter

logger = logging.getLogger(__name__)

# ReActV2 termination reasons that mean the agent actually answered.
_ANSWERED_TERMINATIONS = frozenset({"submit", "forced_submit"})


class AgentStoppedError(RuntimeError):
    """The agent loop ended without calling ``submit`` and without a reply."""


class ModelToolsUnsupportedError(RuntimeError):
    """The model's host rejected the tool calls that every Pi turn sends.

    The message is the host's own error text. The chat puts a translated
    sentence before it (code ``model_tools_unsupported``).
    """


def _require_answer(
    prediction: dspy.Prediction | None,
    reply_text: str,
    *,
    next_step: str = "Check the editor, then send your message again or pick a different model.",
) -> None:
    """Fail a turn that ended without the agent ever answering.

    A reasoning model that spends its whole output budget thinking returns no
    tool call; ReActV2 then breaks out of the loop and its forced ``submit``
    can come back empty too. Reporting that as a finished turn shows the user
    a bare "Done." while nothing they asked for happened.

    Args:
        prediction: The loop's final prediction; ``None`` when none arrived.
        reply_text: The reply streamed or carried by the final prediction.
        next_step: The sentence telling the user what to do next.

    Raises:
        AgentStoppedError: When the reply is empty and the loop did not end
            on a ``submit`` call.
    """
    if reply_text.strip():
        return
    reason = getattr(prediction, "termination_reason", None) if prediction is not None else "no_prediction"
    if reason in _ANSWERED_TERMINATIONS:
        return
    logger.warning("code agent stopped without answering: termination_reason=%s", reason)
    raise AgentStoppedError(
        "The model stopped before it answered, usually because it ran out of room while thinking. " + next_step
    )


def _format_agent_error(exc: BaseException) -> str:
    """Produce a short, user-facing message from an agent failure.

    Walks through ``BaseExceptionGroup`` to the first leaf exception so
    structured-concurrency groups resolve to their underlying cause.
    Network-level failures are rewritten to a friendlier message.

    Args:
        exc: The exception (possibly a ``BaseExceptionGroup``) raised by the agent.

    Returns:
        A short string suitable for surfacing to the end user.
    """
    leaf = exc
    while isinstance(leaf, BaseExceptionGroup) and leaf.exceptions:
        leaf = leaf.exceptions[0]
    text = str(leaf).strip()
    name = type(leaf).__name__
    if not text:
        return name or "code agent failed"
    if isinstance(leaf, AgentStoppedError):
        return text
    if isinstance(leaf, ModelToolsUnsupportedError):
        return _PROVIDER_ERROR_PREFIX.sub("", text, count=1).strip() or text
    if "Cannot connect to host" in text or "nodename nor servname" in text:
        return "Can't reach the model provider. Check your network and try again."
    provider_text = _PROVIDER_ERROR_PREFIX.sub("", text, count=1).strip()
    if provider_text and provider_text != text:
        return provider_text
    return f"{name}: {text}" if name not in text else text


# dspy and litellm wrap a provider refusal as "[model] litellm.X: X:
# Litellm_proxyException - <provider text>". Only the provider text helps the
# user, for example a provider's "You've hit your rate limit".
_PROVIDER_ERROR_PREFIX = re.compile(r"^(?:\[[^\]]*\]\s*)?(?:litellm\.\w+:\s*)?(?:\w+:\s*)?\w+Exception\s+-\s+")


# Provider phrasings for a prompt that overflowed the model's context window;
# matched case-insensitively across the exception chain because the overflow
# often surfaces as a plain provider 400 rather than litellm's typed error.
_CONTEXT_OVERFLOW_PATTERNS = (
    "context window",
    "context length",
    "context_length_exceeded",
    "prompt is too long",
    "input is too long",
    "too many tokens",
    "maximum prompt length",
)


def _agent_error_payload(exc: BaseException) -> dict[str, str]:
    """Build the ``error`` SSE event data for an agent failure.

    Alongside the human-readable text, attaches a stable machine ``code`` the
    frontend maps to a localized message. Currently classified:
    ``context_too_long`` — the turn overflowed the model's context window
    (litellm's ``ContextWindowExceededError`` or an equivalent provider
    message anywhere in the exception chain), and
    ``model_tools_unsupported`` — the model's host rejected the turn's tool
    calls (:class:`ModelToolsUnsupportedError`). A context overflow wins.

    Args:
        exc: The exception (possibly a ``BaseExceptionGroup``) raised by the agent.

    Returns:
        Event data with ``error`` text and, when classified, a ``code``.
    """
    payload = {"error": _format_agent_error(exc)}
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        leaf = stack.pop()
        if id(leaf) in seen:
            continue
        seen.add(id(leaf))
        text = str(leaf).lower()
        if type(leaf).__name__ == "ContextWindowExceededError" or any(
            pattern in text for pattern in _CONTEXT_OVERFLOW_PATTERNS
        ):
            payload["code"] = "context_too_long"
            break
        if isinstance(leaf, ModelToolsUnsupportedError):
            payload["code"] = "model_tools_unsupported"
        if isinstance(leaf, BaseExceptionGroup):
            stack.extend(leaf.exceptions)
        stack.extend(linked for linked in (leaf.__cause__, leaf.__context__) if linked is not None)
    return payload


_LOCALE_LANGUAGE_NAMES = {
    "ar": "Arabic",
    "de": "German",
    "en": "English",
    "es": "Spanish",
    "fa": "Persian",
    "fr": "French",
    "he": "Hebrew",
    "hi": "Hindi",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "pt": "Portuguese",
    "ru": "Russian",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "yue": "Cantonese",
    "zh": "Chinese",
}


def _reply_language(locale: str | None) -> str:
    """Resolve a UI locale code to the language name the agent replies in.

    Args:
        locale: UI locale code sent by the client (e.g. ``he``, ``en-GB``,
            ``zh-Hans``), or None when the client sent none.

    Returns:
        An English language name (e.g. ``"Hebrew"``). Unknown or missing
        locales fall back to Hebrew, the product's base language.
    """
    primary = (locale or "").split("-", 1)[0].strip().lower()
    return _LOCALE_LANGUAGE_NAMES.get(primary, "Hebrew")


def _extract_reasoning_token(chunk: object) -> str | None:
    """Pull a thinking/reasoning token from a raw LiteLLM streaming chunk.

    Handles the conventions in the wild:
      - LiteLLM-normalized: ``delta.reasoning_content`` (string). Emitted by
        Fireworks, DeepSeek, OpenAI o-series, and most reasoning providers.
      - OpenRouter passthrough: ``delta.reasoning`` (string) on responses that
        skip LiteLLM's normalization (direct/BYOK OpenRouter calls).
      - Detail blocks: ``delta.reasoning_details`` — MiniMax ``reasoning_split``
        and OpenRouter both use it; blocks carry ``text`` (``reasoning.text``)
        or ``summary`` (``reasoning.summary``, OpenAI-style summarized CoT).

    Args:
        chunk: A streaming chunk object from LiteLLM.

    Returns:
        The reasoning token text, or ``None`` when the chunk has no reasoning content.
    """
    choices = getattr(chunk, "choices", None)
    if not choices:
        return None
    delta = getattr(choices[0], "delta", None)
    if delta is None:
        return None
    content = getattr(delta, "reasoning_content", None)
    if isinstance(content, str) and content:
        return content
    plain = getattr(delta, "reasoning", None)
    if isinstance(plain, str) and plain:
        return plain
    details = getattr(delta, "reasoning_details", None)
    if isinstance(details, list) and details:
        parts: list[str] = []
        for block in details:
            if isinstance(block, dict):
                text = block.get("text") or block.get("summary")
            else:
                text = getattr(block, "text", None) or getattr(block, "summary", None)
            if isinstance(text, str) and text:
                parts.append(text)
        if parts:
            return "".join(parts)
    return None


# The part of an open JSON string that decodes on its own. It stops before the
# closing quote, before a half-received escape, and before a high surrogate
# whose low half did not arrive.
_JSON_STRING_BODY = re.compile(
    r"""(?:[^"\\]++|\\[^u]|\\u(?![dD][89abAB])[0-9a-fA-F]{4}|\\u[dD][89abAB][0-9a-fA-F]{2}\\u[0-9a-fA-F]{4})*+"""
)
# The longest wait for the rest of an escape: a surrogate pair without its last digit.
_JSON_ESCAPE_WAIT = len(r"\ud83d\ude0")
# The same part of a string that nobody decodes: only its closing quote matters.
_JSON_STRING_SKIP = re.compile(r"""(?:[^"\\]++|\\.)*+""", re.DOTALL)
_JSON_MARK = re.compile(r"""["{}\[\]:,]""")


class _NativeSubmitArgExtractor:
    """Recover token-level streaming of a submit argument under native function calling.

    With native function calling the provider streams the ``submit`` tool's
    arguments directly, as raw JSON of the shape ``{<arg>: "..."}``. This
    walks the JSON once to find where the target argument's value opens, then
    decodes only the new characters as they arrive. It never reads the
    arguments again from their start: that cost grew with the square of their
    length, on the event loop.

    One instance per agent turn; call ``reset`` between loop iterations.
    """

    def __init__(self, target_arg: str) -> None:
        """Bind the extractor to a specific submit argument name.

        Args:
            target_arg: JSON key whose value should be streamed — ``reply``
                for the code agent or ``assistant_message`` for the generalist.
        """
        self._target_arg = target_arg
        self.reset()

    def feed(self, chunk: str) -> str | None:
        """Append a chunk and return the newly streamed slice of the target arg.

        Args:
            chunk: Latest fragment of the submit call's ``arguments`` JSON.

        Returns:
            The new characters of the target argument since the last
            successful feed, or ``None`` when the partial JSON has not yet
            exposed any additional content for the target arg.
        """
        if not chunk or self._closed:
            return None
        self._buffer += chunk
        if not self._open:
            self._seen.write(chunk)
            if not self._find_value():
                return None
        body = _JSON_STRING_BODY.match(self._buffer)
        end = body.end() if body else 0
        raw, self._buffer = self._buffer[:end], self._buffer[end:]
        # A longer rest is a broken escape, which no later text can repair.
        self._closed = self._buffer.startswith('"') or len(self._buffer) > _JSON_ESCAPE_WAIT
        return self._decode(raw) or None

    def _decode(self, raw: str) -> str | None:
        """Decode the inside of a JSON string, and close the stream when it is invalid.

        Args:
            raw: Whole characters and escapes, without the quotes.

        Returns:
            The text, or ``None`` when it is not valid JSON.
        """
        try:
            return jiter.from_json(f'"{raw}"'.encode())
        except ValueError:
            self._closed = True
            return None

    def _find_value(self) -> bool:
        """Walk the new text up to the target argument's opening quote.

        The buffer keeps only a half-received escape. An open top-level key
        collects apart from it, so the walk never reads a part of a key again.

        Returns:
            Whether the target argument's value is open.
        """
        text, at = self._buffer, 0
        while not self._closed:
            if self._in_string:
                body = _JSON_STRING_SKIP.match(text, at)
                end = body.end() if body else at
                if self._in_key:
                    self._key.write(text[at:end])
                at = end
                if not text.startswith('"', at):
                    break
                if self._in_key:
                    self._is_target = self._decode(self._key.getvalue()) == self._target_arg
                    self._key = io.StringIO()
                self._in_string = self._in_key = False
                at += 1
                continue
            mark = _JSON_MARK.search(text, at)
            if mark is None:
                at = len(text)
                break
            at = mark.end()
            if mark[0] == '"':
                if self._depth == 1 and self._mark == ":" and self._is_target:
                    self._buffer = text[at:]
                    self._open = self._prefix_is_valid()
                    self._closed = not self._open
                    return self._open
                self._in_string = True
                self._in_key = self._depth == 1 and self._mark in ("{", ",")
                continue
            self._mark = mark[0]
            self._depth += {"{": 1, "[": 1, "}": -1, "]": -1}.get(self._mark, 0)
        self._buffer = text[at:]
        return False

    def _prefix_is_valid(self) -> bool:
        """Parse the text up to the opening quote, once, so damaged JSON streams nothing.

        Returns:
            Whether the text so far is the start of a valid object.
        """
        seen = self._seen.getvalue()
        self._seen = io.StringIO()
        try:
            parsed = jiter.from_json(seen[: len(seen) - len(self._buffer)].encode(), partial_mode="trailing-strings")
        except ValueError:
            return False
        # The partial parser stops at a missing comma without an error, so the
        # value itself must be there.
        return isinstance(parsed, dict) and parsed.get(self._target_arg) == ""

    def reset(self) -> None:
        """Drop accumulated state between ReAct loop iterations."""
        self._buffer = ""
        self._seen = io.StringIO()
        self._key = io.StringIO()
        self._depth = 0
        self._mark = ""
        self._in_string = False
        self._in_key = False
        self._is_target = False
        self._open = False
        self._closed = False
