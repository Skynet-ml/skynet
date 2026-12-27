"""DSPy language model factory.

Builds ``dspy.LM`` instances from ``ModelConfig`` while filtering out
``None`` optional fields so LiteLLM does not reject the call.
"""

import asyncio
import contextlib
import copy
import logging
import threading
from collections.abc import Generator, Mapping
from dataclasses import asdict, dataclass
from typing import Any, NamedTuple

import dspy
import dspy.clients.lm as dspy_lm
import httpx
import litellm
from anyio import from_thread
from openai import AsyncOpenAI, Omit, OpenAI
from pydantic import BaseModel

from ..api.model_catalog import default_effort_for
from ..billing.byok_upstreams import NO_KEY, validate_custom_base
from ..billing.credential_safety import (
    credential_fragments,
    redact_secret_bytes,
    redact_secret_text,
    redact_secret_value,
)
from ..billing.mcp_broker import _pinned_address, _PinnedTransport
from ..billing.model_gateway import ROUTE_KEY, raise_gateway_stop
from ..billing.pricing import ModelUsage
from ..billing.runtime import UsagePendingError
from ..billing.signals import BudgetReached
from ..config import app_env, settings
from ..exceptions import InfrastructureInterruptionError, ServiceError
from ..local.managed_models import HOSTED_INFERENCE_KEY
from ..models import ModelConfig
from ..storage.artifacts import HalfCharacterJoiner, make_well_formed

try:
    from litellm.litellm_core_utils.streaming_handler import CustomStreamWrapper
except ImportError:  # pragma: no cover - depends on litellm internals
    CustomStreamWrapper = None

try:
    from litellm.llms.openrouter.chat.transformation import OpenRouterChatCompletionStreamingHandler
except ImportError:  # pragma: no cover - depends on litellm internals
    OpenRouterChatCompletionStreamingHandler = None

logger = logging.getLogger("app.service_gateway.language_models")

_DEFAULT_REASONING_MAX_TOKENS = 4000
"""Floor on ``max_tokens`` for chat-style replies. Below this a reasoning model
can truncate mid-``tool_calls`` and emit a malformed call that dspy's ToolCalls
parser rejects with a ValidationError."""

_OPENAI_REASONING_MAX_TOKENS = 16000
"""Mandatory ``max_tokens`` floor for OpenAI reasoning models — dspy validates
``max_tokens >= 16000`` (and ``temperature == 1.0``) at ``dspy.LM`` init."""

# ``ModelConfig.extra`` field that marks a call which the API process makes on a user's saved key (SKY-1708).
OWN_KEY_CALL = "_skynet_own_key_call"
# LiteLLM can use its own HTTP client in place of the pinned one, for example for its ``responses/`` models.
# Such a call then gets this host, which no DNS server knows, so it fails and never reaches the user's endpoint
# without the address check.
_PINNED_ONLY_BASE = "https://own-endpoint.invalid/v1"

_TRANSIENT_GATEWAY_CODES = frozenset({"provider_interrupted", "provider_transport_interruption"})


def _gateway_failure_code(error: BaseException) -> str | None:
    """Read only a structured error code returned by Skynet's trusted model relay.

    Args:
        error: Provider SDK exception, possibly wrapping an HTTP response.

    Returns:
        Stable relay error code, or None when the provider SDK discarded it.
    """
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        response = getattr(current, "response", None)
        documents: list[Any] = []
        if isinstance(response, httpx.Response):
            with contextlib.suppress(ValueError):
                documents.append(response.json())
        for attribute in ("body", "error", "message"):
            value = getattr(current, attribute, None)
            if isinstance(value, Mapping):
                documents.append(value)
        for document in documents:
            detail = document.get("error") if isinstance(document.get("error"), Mapping) else document
            code = detail.get("type") or detail.get("code")
            if isinstance(code, str):
                return code
        pending.extend(
            nested for nested in (current.__cause__, current.__context__) if isinstance(nested, BaseException)
        )
    return None


def _is_openai_reasoning_model(model_name: str) -> bool:
    """Detect OpenAI reasoning models (gpt-5.x, o1/o3/o4 series).

    These require ``temperature=1.0`` and ``max_tokens >= 16000`` at ``dspy.LM``
    init; they also emit thinking on the ``reasoning_content`` channel when
    ``reasoning_effort`` is set. Fireworks/OpenRouter hosts of these models
    don't share the same constraints, so we scope to the ``openai/`` prefix.

    Args:
        model_name: The fully-qualified model identifier.

    Returns:
        True when ``model_name`` is an OpenAI-hosted reasoning model.
    """
    lower = model_name.lower()
    if not lower.startswith("openai/"):
        return False
    tail = lower.removeprefix("openai/")
    return tail.startswith(("gpt-5", "o1", "o3", "o4"))


def apply_model_reasoning_config(config: ModelConfig) -> ModelConfig:
    """Return a copy of ``config`` with model-specific reasoning defaults applied.

    Mirrors the provider knobs the production generalist agent relies on so any
    code path that builds a student/agent LM from a bare ``ModelConfig`` gets a
    safe ``max_tokens`` floor and the right reasoning extras — without which a
    minimax/reasoning model with no ``max_tokens`` truncates into malformed
    ``tool_calls`` (a dspy ToolCalls ValidationError).

    Defaults, by provider:

    - **Native MiniMax** (``minimax/...``): ``extra_body={"reasoning_split": true}``
      surfaces the interleaved ``<think>`` channel; ``max_tokens`` floored at 4000.
    - **OpenAI reasoning models** (``openai/gpt-5.*``, ``openai/o1|o3|o4*``):
      ``reasoning_effort="medium"``, ``temperature=1.0``, ``max_tokens`` floored
      at 16000.
    - **Everything else** (incl. Fireworks/OpenRouter MiniMax): ``max_tokens``
      floored at 4000, no reasoning knob.

    Caller-supplied values win: a larger ``max_tokens`` is never shrunk, an
    explicit ``temperature`` is never overwritten, and ``config.extra`` overrides
    the model-specific extras on conflict.

    Args:
        config: Provider-agnostic model configuration to normalize.

    Returns:
        A new ``ModelConfig`` with the reasoning defaults merged in.
    """
    lower = config.name.lower()
    model_extra: dict[str, object] = {}
    floor = _DEFAULT_REASONING_MAX_TOKENS
    temperature = config.temperature

    is_native_minimax = lower.startswith("minimax/") or (
        "minimax" in lower and "fireworks" not in lower and "openrouter" not in lower
    )
    if is_native_minimax:
        model_extra["extra_body"] = {"reasoning_split": True}
    elif _is_openai_reasoning_model(config.name):
        model_extra["reasoning_effort"] = "medium"
        floor = _OPENAI_REASONING_MAX_TOKENS
        if temperature is None:
            temperature = 1.0

    max_tokens = floor if config.max_tokens is None else max(config.max_tokens, floor)
    return config.model_copy(
        update={
            "max_tokens": max_tokens,
            "temperature": temperature,
            "extra": {**model_extra, **config.extra},
        }
    )


def _apply_managed_gateway(lm_kwargs: dict[str, object]) -> None:
    """Route a managed call through the self-hosted LiteLLM proxy when configured.

    A BYOK call already carries the user's ``api_key`` (stamped onto the
    ModelConfig by the run-path bridge); a managed call does not — so the
    presence of ``api_key`` distinguishes the two here without threading the
    token source down to the LM factory. When a proxy URL is configured and the
    call is managed (no ``api_key``) and not already pinned to a specific
    endpoint (no ``base_url``), point it at the proxy via litellm's
    ``litellm_proxy/`` provider and authenticate with the managed virtual key,
    so all platform inference flows through one metered seam. A no-op when no
    proxy is configured, leaving the default dspy → provider path unchanged;
    BYOK and endpoint-pinned calls are never rerouted.

    Args:
        lm_kwargs: The ``dspy.LM`` kwargs assembled so far, mutated in place.
    """
    if "api_key" in lm_kwargs or "base_url" in lm_kwargs:
        return
    proxy_url = settings.litellm_proxy_url
    if not proxy_url:
        return
    lm_kwargs["base_url"] = proxy_url
    if settings.litellm_proxy_api_key is not None:
        lm_kwargs["api_key"] = settings.litellm_proxy_api_key.get_secret_value()
    # Address the proxy through litellm's dedicated ``litellm_proxy/`` provider so
    # the OpenRouter slug reaches it intact. Without the prefix litellm resolves
    # the bare provider segment itself (``openai/gpt-4o-mini`` -> openai provider,
    # sending just ``gpt-4o-mini``), and the proxy's ``*`` -> ``openrouter/*``
    # wildcard then can't reconstruct a real slug. A leading ``openrouter/`` is
    # dropped first because that wildcard re-adds it — otherwise an already
    # OpenRouter-prefixed id (``openrouter/minimax/...``) would double-prefix.
    model = lm_kwargs.get("model")
    if isinstance(model, str):
        lm_kwargs["model"] = f"litellm_proxy/{model.removeprefix('openrouter/')}"


def _translate_gateway_reasoning(lm_kwargs: dict[str, object]) -> None:
    """Mirror reasoning controls into OpenRouter's native ``reasoning`` param.

    Calls that reach OpenRouter (directly via an ``openrouter/`` id, or through
    the LiteLLM proxy whose wildcard fronts OpenRouter) lose the OpenAI-style
    ``reasoning_effort`` kwarg: LiteLLM doesn't map it onto OpenRouter's
    ``reasoning`` request param — so a user-picked effort was a no-op and
    opt-in thinking models (Anthropic, Gemini) never streamed reasoning.
    The effort passes through verbatim: OpenRouter now lists ``max`` for
    Claude as well, and the catalog tells clients each model's exact levels.
    ``summary="auto"`` explicitly opts into streamed reasoning summaries for
    models such as OpenAI's GPT-5 family, which do not expose raw chain-of-thought
    tokens.

    The kwarg is kept (aligned to the native value) rather than popped: dspy's
    ``Reasoning`` signature field injects ``reasoning_effort="low"`` at call
    time whenever the LM carries no effort of its own, and OpenRouter rejects
    requests whose ``reasoning_effort`` and ``reasoning.effort`` disagree.
    A ``max`` kwarg stays here so dspy makes ``Reasoning`` fields native;
    ``MeteredLM`` removes it from the wire (SKY-1324).

    Args:
        lm_kwargs: The ``dspy.LM`` kwargs assembled so far, mutated in place.
    """
    model = lm_kwargs.get("model")
    if not isinstance(model, str) or not model.startswith(("litellm_proxy/", "openrouter/")):
        return
    effort = lm_kwargs.get("reasoning_effort")
    if not isinstance(effort, str) or not effort:
        return
    mapped = effort
    body = lm_kwargs.get("extra_body")
    merged = dict(body) if isinstance(body, dict) else {}
    native = merged.setdefault("reasoning", {})
    if isinstance(native, dict):
        native.setdefault("effort", mapped)
        native.setdefault("summary", "auto")
        if isinstance(native.get("effort"), str) and native["effort"]:
            mapped = native["effort"]
    lm_kwargs["reasoning_effort"] = mapped
    lm_kwargs["extra_body"] = merged


# One lock for every MeteredLM: ``LM.copy()`` shallow-copies instances, so an
# instance-level lock would be shared anyway, and contention is a few dozen
# nanoseconds per LM call against a network round-trip.
_USAGE_LOCK = threading.Lock()


@dataclass
class LmUsageTotals:
    """Running usage aggregate for one job LM and every internal copy of it.

    ``total_found``/``split_found`` distinguish "zero usage" from "usage not
    tracked" (mocked providers), mirroring the ``None`` contract of
    :func:`total_tokens_from_history` / :func:`usage_by_model_from_history`.
    """

    calls: int = 0
    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_found: bool = False
    split_found: bool = False
    reported_cost_usd: float = 0.0
    reported_input_tokens: int = 0
    reported_output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    reported_cache_read_tokens: int = 0
    reported_cache_write_tokens: int = 0
    reported_reasoning_tokens: int = 0
    model_ms: int = 0
    # Calls whose provider left the value out. A sum over such calls is only a part of the total.
    calls_without_cost: int = 0
    calls_without_cache_read: int = 0
    calls_without_reasoning: int = 0
    # Whether the last call on a user's own key failed (see OwnKeyLM). The copies of an LM share it.
    own_key_failed: bool = False

    def note_missing(self, usage: object) -> None:
        """Count the values that one call's provider did not report.

        Args:
            usage: The call's ``usage`` block, or ``None`` when it has no token counts.
        """
        prompt_details = _field(usage, "prompt_tokens_details")
        completion_details = _field(usage, "completion_tokens_details")
        self.calls_without_cost += _usage_reported_cost(usage) is None
        self.calls_without_cache_read += (
            _field(prompt_details, "cached_tokens") is None and _field(usage, "cache_read_input_tokens") is None
        )
        self.calls_without_reasoning += _field(completion_details, "reasoning_tokens") is None

    def add_split(self, usage: object, split: tuple[int, int]) -> None:
        """Fold one call's input/output split and its cost evidence into the totals.

        A call whose provider reported its own cost adds that cost and marks its
        tokens as covered; otherwise its cache and reasoning counts are kept so
        the charge can price them at their own rates. A covered call keeps its
        cache and reasoning counts too, apart, so the Usage tab can show them.

        Args:
            usage: The call's ``usage`` block.
            split: The call's ``(input_tokens, output_tokens)``.
        """
        self.input_tokens += split[0]
        self.output_tokens += split[1]
        self.split_found = True
        self.model_ms += _count(_field(usage, "model_ms"))
        self.note_missing(usage)
        cost = _usage_reported_cost(usage)
        cache_read, cache_write, reasoning = _usage_token_details(usage)
        if cost is not None:
            self.reported_cost_usd += cost
            self.reported_input_tokens += split[0]
            self.reported_output_tokens += split[1]
            self.reported_cache_read_tokens += cache_read
            self.reported_cache_write_tokens += cache_write
            self.reported_reasoning_tokens += reasoning
            return
        self.cache_read_tokens += cache_read
        self.cache_write_tokens += cache_write
        self.reasoning_tokens += reasoning

    def model_usage(self, model: str) -> ModelUsage:
        """Return these totals as a priced-usage row for ``model``.

        Args:
            model: The model id the totals belong to.

        Returns:
            The :class:`ModelUsage` carrying tokens and any reported cost.
        """
        return ModelUsage(
            model=model,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            reported_cost_usd=self.reported_cost_usd,
            reported_input_tokens=self.reported_input_tokens,
            reported_output_tokens=self.reported_output_tokens,
            cache_read_tokens=self.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens,
            reasoning_tokens=self.reasoning_tokens,
            reported_cache_read_tokens=self.reported_cache_read_tokens,
            reported_cache_write_tokens=self.reported_cache_write_tokens,
            reported_reasoning_tokens=self.reported_reasoning_tokens,
        )


# None (the default everywhere, including the API process) means unmetered —
# the gate costs nothing until a job child installs it.
_job_lm_gate: threading.BoundedSemaphore | None = None


def activate_job_lm_budget(max_concurrency: int) -> None:
    """Install a process-wide ceiling on concurrent LM calls.

    Called once per job child (``run_service_in_subprocess``) so the engine's
    eval threads can never put more than ``max_concurrency`` LM calls in
    flight at once.
    Excess callers block in ``MeteredLM.forward`` until a permit frees; the
    per-call timeout still bounds each held permit, so the gate cannot wedge
    a run. Only the sync path is gated: optimizers evaluate on threads, and
    the async agent surfaces run in the API process where no budget is
    installed.

    Args:
        max_concurrency: Ceiling on in-flight LM calls; ``<= 0`` removes the
            gate.
    """
    global _job_lm_gate
    _job_lm_gate = threading.BoundedSemaphore(max_concurrency) if max_concurrency > 0 else None


# None outside a job child: the API process builds LMs for every interactive
# turn and must not pin them. A job child activates it so a failed or killed
# run can still report what it spent (see job_usage_snapshot).
_job_lm_registry: "list[MeteredLM] | None" = None


def activate_job_usage_registry() -> None:
    """Start tracking every ``MeteredLM`` built in this process from now on.

    Called once per job child, next to :func:`activate_job_lm_budget`. The
    optimizer only reports usage in its final result; a run that fails, is
    cancelled, or times out never produces one, so the child reports this
    registry's running totals with each progress and error event instead.
    """
    global _job_lm_registry
    _job_lm_registry = []


def job_usage_snapshot() -> list[dict[str, Any]]:
    """Return the usage every tracked LM has accrued so far, as result-style rows.

    Rows have the shape of a run result's ``usage_by_model`` entries, so the
    worker prices a partial run exactly like a finished one. Never raises: a
    snapshot is best-effort telemetry riding on an event.

    Returns:
        One row per model with tracked usage, or ``[]`` when no registry is
        active or nothing was tracked.
    """
    registry = _job_lm_registry
    if not registry:
        return []
    try:
        usages = model_usages_from_history(*list(registry)) or []
    except Exception:
        logger.debug("job usage snapshot failed", exc_info=True)
        return []
    return [asdict(usage) for usage in usages]


class _WholeCharacterStream:
    """A DSPy ``send_stream`` whose chunks hold no half character.

    A provider can cut an emoji between two chunks, or send half of one. The
    relay to Pi, LiteLLM's stream builder and the browser all fail on a half
    (SM-i-1). DSPy sends the chunk objects that it builds the reply from, so a
    change in place repairs both the stream and the reply.
    """

    def __init__(self, stream: Any) -> None:
        """Wrap ``stream``.

        Args:
            stream: The caller's ``send_stream``.
        """
        self._stream = stream
        self._joiner = HalfCharacterJoiner()
        # The OpenRouter provider that serves the reply. LiteLLM drops it when it joins the chunks.
        self.provider: str | None = None

    async def send(self, item: Any) -> None:
        """Repair a model chunk, and send the item.

        Args:
            item: A LiteLLM chunk, or another item of the stream.
        """
        provider = getattr(item, "provider", None)
        if isinstance(provider, str):
            self.provider = provider
        for choice in getattr(item, "choices", None) or []:
            self._repair(getattr(choice, "delta", None), (getattr(choice, "index", 0),))
        await self._stream.send(item)

    def _repair(self, value: Any, path: tuple[Any, ...]) -> Any:
        """Repair each string of one delta in place.

        Args:
            value: The delta, or a value in it.
            path: The value's place, which is the same in each chunk of one text.

        Returns:
            The repaired value.
        """
        if isinstance(value, str):
            return self._joiner.join(path, value)
        if isinstance(value, list):
            for position, item in enumerate(value):
                # Each tool call names its place in the reply, because a chunk can hold only the second one.
                place = item.get("index") if isinstance(item, dict) else getattr(item, "index", None)
                value[position] = self._repair(item, (*path, position if place is None else place))
            return value
        fields = [value] if isinstance(value, dict) else []
        if isinstance(value, BaseModel):
            fields = [value.__dict__, value.__pydantic_extra__ or {}]
        for values in fields:
            for name, item in values.items():
                values[name] = self._repair(item, (*path, name))
        return value


@contextlib.contextmanager
def _whole_character_stream(*, ask_usage: bool) -> Generator[_WholeCharacterStream | None]:
    """Run a call in a context in which DSPy streams whole characters, when it streams.

    The context also makes DSPy ask for the provider's token usage. A host such
    as the LiteLLM proxy sends none in a stream unless asked, and LiteLLM then
    counts the messages itself, without the tools, so the chat's context size
    and its charge came out too low (SKY-1459).

    Args:
        ask_usage: Whether the host is known to accept the usage request.

    Yields:
        The stream, or ``None`` when DSPy does not stream.
    """
    stream = dspy.settings.send_stream
    if stream is None:
        yield None
        return
    whole = _WholeCharacterStream(stream)
    with dspy.context(send_stream=whole, track_usage=ask_usage or dspy.settings.track_usage):
        yield whole


def _with_provider(response: Any, stream: _WholeCharacterStream | None) -> Any:
    """Put the provider that the chunks named on the reply built from them.

    A reply that did not stream already names it.

    Args:
        response: The LiteLLM response.
        stream: The stream of the call, or ``None``.

    Returns:
        The response.
    """
    if stream is not None and stream.provider and isinstance(response, litellm.ModelResponse):
        response.provider = stream.provider
    return response


class MeteredLM(dspy.LM):
    """``dspy.LM`` that aggregates usage instead of retaining call history.

    A single optimization makes thousands of LM calls, and stock ``dspy.LM``
    keeps each one's full prompt + raw response three times over (per-LM
    ``history``, module-level ``GLOBAL_HISTORY``, per-module history) for up
    to 10,000 entries — tens to hundreds of MB pinned for the whole run, and
    permanently in the API process for agent calls. The repo only
    ever consumed history as aggregate counts, so ``update_history`` reduces
    each entry to running totals and drops it.

    Because ``LM.copy()`` is a shallow copy, internal copies dspy makes (e.g.
    rollout clones) share the same ``usage_totals`` object — their calls are
    counted too, which plain history misses (``copy()`` resets ``history``).
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Construct the LM and attach a fresh usage aggregate."""
        super().__init__(*args, **kwargs)
        self.usage_totals = LmUsageTotals()
        self.last_request_model: str | None = None
        self.last_response_model: str | None = None
        registry = _job_lm_registry
        if registry is not None:
            with _USAGE_LOCK:
                registry.append(self)

    @property
    def supports_function_calling(self) -> bool:
        """Report native tool-call support, judged on the model behind the proxy.

        LiteLLM's capability map has no ``litellm_proxy/`` entries, so a managed
        LM would report no support and DSPy would drop native tools for every
        managed model. The proxy fronts OpenRouter, so ask about that id.

        Returns:
            Whether the underlying model supports native function calling.
        """
        if isinstance(self.model, str) and self.model.startswith("litellm_proxy/"):
            return bool(litellm.supports_function_calling(model=f"openrouter/{canonical_model_id(self.model)}"))
        return super().supports_function_calling

    @property
    def _host_reports_stream_usage(self) -> bool:
        """Report whether a streamed call may ask its host for token usage.

        A user's own OpenAI-compatible endpoint can refuse the unknown
        ``stream_options`` field, which would fail every chat turn. LiteLLM
        decides for that route: it asks only the addresses OpenAI itself serves.
        The budget relay can forward to such an endpoint, and it meters the
        provider's reply itself, so a call through it does not ask either.

        Returns:
            Whether to ask.
        """
        if getattr(self, "budget_route", None):
            return False
        own_endpoint = self.kwargs.get("base_url") or self.kwargs.get("api_base")
        return not (own_endpoint and self.model.startswith("openai/"))

    def _one_wire_effort(self, kwargs: dict[str, object]) -> dict[str, object]:
        """Drop a top-level ``max`` effort when ``reasoning.effort`` carries it.

        LiteLLM's OpenRouter config rewrites a top-level ``max`` to ``xhigh`` (in
        the proxy and on a direct ``openrouter/`` call) but leaves
        ``reasoning.effort`` alone, so OpenRouter got two efforts and answered
        400 (SKY-1324). ``lm.kwargs`` keeps ``max`` so dspy still treats
        ``Reasoning`` fields as native; only the wire loses the copy. A per-call
        ``None`` overrides ``self.kwargs``, and LiteLLM drops it.

        Args:
            kwargs: The per-call kwargs for ``dspy.LM.forward``.

        Returns:
            The kwargs, with ``reasoning_effort=None`` when the effort is ``max``.
        """
        effort = kwargs.get("reasoning_effort", self.kwargs.get("reasoning_effort"))
        extra_body = kwargs.get("extra_body", self.kwargs.get("extra_body"))
        reasoning = extra_body.get("reasoning") if isinstance(extra_body, Mapping) else None
        if effort == "max" and isinstance(reasoning, Mapping) and reasoning.get("effort"):
            return {**kwargs, "reasoning_effort": None}
        return kwargs

    def _wire_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """Prepare one call's arguments for the provider.

        The provider's client cannot encode half a character, so one in a tool
        result or in the history would end the turn.

        Args:
            kwargs: The per-call kwargs for ``dspy.LM.forward``.

        Returns:
            The kwargs with one effort and well-formed text, and no key for an
            endpoint that has none.
        """
        if self.kwargs.get("api_key") == NO_KEY:
            # The OpenAI client needs a key value, and an empty one makes LiteLLM read OPENAI_API_KEY.
            # So the client keeps the placeholder, and this removes the header that would carry it.
            extra = {**(self.kwargs.get("extra_headers") or {}), **(kwargs.get("extra_headers") or {})}
            kwargs = {**kwargs, "extra_headers": {**extra, "Authorization": Omit()}}
        text = {name: make_well_formed(kwargs[name]) for name in ("prompt", "messages", "tools") if name in kwargs}
        return self._one_wire_effort({**kwargs, **text})

    def forward(self, *args: object, **kwargs: object) -> object:
        """Run the LM call, honouring the job-child LM concurrency budget.

        Args:
            *args: Positional arguments forwarded to ``dspy.LM.forward``.
            **kwargs: Keyword arguments forwarded to ``dspy.LM.forward``.

        Returns:
            The upstream ``dspy.LM.forward`` result.
        """
        kwargs = self._wire_kwargs(kwargs)
        try:
            gate = _job_lm_gate
            with (
                gate or contextlib.nullcontext(),
                _whole_character_stream(ask_usage=self._host_reports_stream_usage) as stream,
            ):
                resp = super().forward(*args, **kwargs)
                return _with_provider(resp, stream)
        except Exception as error:
            route = getattr(self, "budget_route", None)
            if route:
                raise_gateway_stop(route)
                status = getattr(error, "status_code", None)
                if status == 424:
                    raise UsagePendingError("Provider usage must settle before this operation can continue.") from error
                if status == 402 and "budget_reached" in str(error):
                    raise BudgetReached() from error
                if _gateway_failure_code(error) in _TRANSIENT_GATEWAY_CODES:
                    raise InfrastructureInterruptionError("The model provider transport was interrupted.") from error
            raise

    async def aforward(self, *args: Any, **kwargs: Any) -> object:
        """Run the async LM call with the same wire arguments and stream as :meth:`forward`.

        Args:
            *args: Positional arguments forwarded to ``dspy.LM.aforward``.
            **kwargs: Keyword arguments forwarded to ``dspy.LM.aforward``.

        Returns:
            The upstream ``dspy.LM.aforward`` result.
        """
        with _whole_character_stream(ask_usage=self._host_reports_stream_usage) as stream:
            return _with_provider(await super().aforward(*args, **self._wire_kwargs(kwargs)), stream)

    def update_history(self, entry: object) -> None:
        """Fold one call's usage into the running totals and discard the entry.

        Args:
            entry: The history dict stock dspy would have appended; only its
                ``usage`` block and model ids are read.
        """
        # The served-model reveal reads just these two fields of the entry
        # this class otherwise drops (see served_model_from).
        if isinstance(entry, dict):
            request_model = entry.get("model")
            response_model = entry.get("response_model")
            self.last_request_model = request_model if isinstance(request_model, str) else None
            self.last_response_model = response_model if isinstance(response_model, str) else None
        usage = entry.get("usage") if isinstance(entry, dict) else None
        total = _usage_total_tokens(usage)
        split = _usage_in_out_tokens(usage)
        with _USAGE_LOCK:
            totals = self.usage_totals
            totals.calls += 1
            if total is not None:
                totals.total_tokens += total
                totals.total_found = True
            if split is not None:
                totals.add_split(usage, split)
            else:
                totals.note_missing(None)


def _response_without_key(response: httpx.Response, fragments: tuple[str, ...]) -> httpx.Response:
    """Copy a provider's error response without the request headers and without the key.

    Args:
        response: The response that an exception holds.
        fragments: The exact texts to remove.

    Returns:
        The copy, with the status, the headers that a retry reads, and the body when it was read.
    """
    # The body is decoded already, so its old length and encoding do not fit.
    headers = {
        name: redact_secret_text(value, fragments)
        for name, value in response.headers.items()
        if name.lower() not in {"content-length", "content-encoding", "transfer-encoding"}
    }
    try:
        content = redact_secret_bytes(response.content, fragments)
    except httpx.StreamError:
        content = b""
    # The original request holds the key in its headers.
    return httpx.Response(
        response.status_code,
        headers=headers,
        content=content,
        request=httpx.Request("POST", "https://provider.invalid"),
    )


def _without_key(error: BaseException, fragments: tuple[str, ...]) -> None:
    """Remove a key from an exception and from every exception linked to it, in place.

    The exceptions keep their types, because the agent reads them to choose a retry or an error code.

    Args:
        error: The exception of a model call.
        fragments: The exact texts to remove.
    """
    pending: list[BaseException | None] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        current.args = tuple(
            redact_secret_bytes(arg, fragments) if isinstance(arg, bytes) else redact_secret_value(arg, fragments)
            for arg in current.args
        )
        for name, value in list(vars(current).items()):
            if isinstance(value, bytes):
                setattr(current, name, redact_secret_bytes(value, fragments))
            elif isinstance(value, str | list | dict):
                setattr(current, name, redact_secret_value(value, fragments))
            elif isinstance(value, httpx.Response):
                setattr(current, name, _response_without_key(value, fragments))
            elif isinstance(value, httpx.Request):
                # Its headers hold the key.
                setattr(current, name, httpx.Request(value.method, value.url))
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending += [current.__cause__, current.__context__]


class OwnKeyLM(MeteredLM):
    """A model that the hosted API process calls on a user's saved key (SKY-1708).

    A run sends such a call through the model gateway. A chat turn has no
    gateway, so this class gives the call the same two protections: a custom
    endpoint gets one checked address and no redirect, and no error holds the key.
    """

    @property
    def _host_reports_stream_usage(self) -> bool:
        """Report whether a streamed call may ask its host for token usage.

        Returns:
            ``False`` for a custom endpoint, which can refuse the field.
        """
        return not self.kwargs.get("base_url")

    def _caller(self) -> MeteredLM:
        """Return the client that makes the call.

        LiteLLM moves some OpenAI model names to the Responses API, which a custom endpoint does not have and
        which leaves the pinned client. Its generic OpenAI-compatible provider always stays on chat completions.

        Returns:
            This client, or for a custom endpoint a copy with that provider. This client keeps the usage.
        """
        if not self.kwargs.get("base_url"):
            return self
        caller = copy.copy(self)
        caller.model = f"custom_openai/{self.model.removeprefix('openai/')}"
        return caller

    @contextlib.contextmanager
    def _safe_errors(self) -> Generator[None]:
        """Remove the key from the error of a call, and note whether the call failed.

        Yields:
            Nothing.
        """
        try:
            yield
        except Exception as error:
            self.usage_totals.own_key_failed = True
            _without_key(error, credential_fragments(str(self.kwargs.get("api_key") or "")))
            raise
        self.usage_totals.own_key_failed = False

    def _pinned_client(self, on_loop: bool) -> dict[str, Any]:
        """Check the custom endpoint's address now, and build a client that connects only to it.

        DNS can change after the key was saved, so each call checks again.

        Args:
            on_loop: Whether LiteLLM makes this call on an event loop, so it needs the async client.

        Returns:
            The call's arguments; empty for a provider's own endpoint.

        Raises:
            ValueError: When the endpoint is not safe or its name does not resolve.
        """
        base = self.kwargs.get("base_url")
        if not base:
            return {}
        validate_custom_base(base)
        transport = _PinnedTransport(base, _pinned_address(base, False, label="custom provider endpoint"))
        key = self.kwargs.get("api_key")
        client: OpenAI | AsyncOpenAI
        if on_loop:
            on_address = httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False)
            client = AsyncOpenAI(api_key=key, base_url=base, http_client=on_address)
        else:
            client = OpenAI(
                api_key=key,
                base_url=base,
                http_client=httpx.Client(transport=transport, follow_redirects=False, trust_env=False),
            )
        # LiteLLM's generic provider refuses an effort, but the saved endpoint can declare that it takes one.
        return {"client": client, "base_url": _PINNED_ONLY_BASE, "allowed_openai_params": ["reasoning_effort"]}

    def forward(self, *args: object, **kwargs: object) -> object:
        """Run the call on the checked address.

        Args:
            *args: Positional arguments forwarded to :meth:`MeteredLM.forward`.
            **kwargs: Keyword arguments forwarded to :meth:`MeteredLM.forward`.

        Returns:
            The upstream result.
        """
        # DSPy streams a synchronous call on the event loop of the thread that started this one.
        streams = dspy.settings.send_stream is not None
        with self._safe_errors():
            pinned = self._pinned_client(on_loop=streams)
            try:
                return MeteredLM.forward(self._caller(), *args, **{**kwargs, **pinned})
            finally:
                if pinned:
                    # A stopped turn closes its loop first, and the client then ends with it.
                    with contextlib.suppress(Exception):
                        if streams:
                            from_thread.run(pinned["client"].close)
                        else:
                            pinned["client"].close()

    async def aforward(self, *args: Any, **kwargs: Any) -> object:
        """Run the async call on the checked address.

        Args:
            *args: Positional arguments forwarded to :meth:`MeteredLM.aforward`.
            **kwargs: Keyword arguments forwarded to :meth:`MeteredLM.aforward`.

        Returns:
            The upstream result.
        """
        with self._safe_errors():
            pinned = await asyncio.to_thread(self._pinned_client, on_loop=True)
            try:
                return await MeteredLM.aforward(self._caller(), *args, **{**kwargs, **pinned})
            finally:
                if pinned:
                    await pinned["client"].close()


def build_language_model(config: ModelConfig, *, disable_cache: bool = False) -> dspy.LM:
    """Construct a DSPy language model from a ModelConfig.

    Only non-None optional fields (temperature, base_url, max_tokens) are
    forwarded to ``dspy.LM`` to avoid LiteLLM rejecting unexpected None values.
    Extra kwargs from ``config.extra`` are merged in last. When a budget-relay
    call sets no output limit, a default one is added so the relay can price it.

    Args:
        config: Provider-agnostic model configuration.
        disable_cache: When True, force ``cache=False`` so retries always hit
            the provider. Used for user-facing surfaces (agents, serve) where
            replaying a cached response would defeat the regenerate action.

    Returns:
        A configured ``dspy.LM`` ready for use by an optimizer.

    Raises:
        ServiceError: When ``dspy.LM`` rejects the configuration.
    """

    model_name = config.name.strip("/")
    # Default per-request timeout guards against a provider that accepts the
    # connection but never sends a response — without it the SSL socket read
    # blocks forever and wedges the whole optimization run. Set before the
    # config.extra merge below so an explicit per-model timeout still wins.
    # dspy defaults to ``num_retries=3``; with our per-call timeout that lets a
    # hung provider burn up to ``(retries + 1) * timeout`` seconds of silence,
    # which meets or exceeds ``job_stall_timeout_seconds`` and trips the run's
    # stall watchdog *before* the call itself errors — turning a recoverable
    # per-call timeout into an opaque whole-run failure (observed: a GEPA
    # reflection call wedged ~1800s and the watchdog killed a 9-hour run). Cap
    # retries so the worst-case attempt sequence finishes under the watchdog
    # with one timeout of margin, keeping the watchdog's documented invariant
    # ("a hung call times out first") true even with retries.
    safe_attempts = max(1, int(settings.job_stall_timeout_seconds // settings.lm_request_timeout_seconds) - 1)
    lm_kwargs: dict[str, object] = {
        "model": model_name,
        "timeout": settings.lm_request_timeout_seconds,
        "num_retries": safe_attempts - 1,
    }
    if config.temperature is not None:
        lm_kwargs["temperature"] = config.temperature
    if config.base_url:
        lm_kwargs["base_url"] = config.base_url
    if config.max_tokens is not None:
        lm_kwargs["max_tokens"] = config.max_tokens
    lm_kwargs.update(config.extra)
    hosted_inference = bool(lm_kwargs.pop(HOSTED_INFERENCE_KEY, False))
    if hosted_inference:
        lm_kwargs["model"] = f"litellm_proxy/{model_name.removeprefix('openrouter/')}"
        lm_kwargs.setdefault("max_tokens", _OPENAI_REASONING_MAX_TOKENS)
    extra_body = lm_kwargs.get("extra_body")
    reasoning_off = (
        isinstance(extra_body, dict)
        and isinstance(extra_body.get("reasoning"), dict)
        and extra_body["reasoning"].get("enabled") is False
    )
    # A side call (thinking label, next-message suggestion) turns reasoning
    # off on purpose; a default effort would turn it back on, and the model
    # would think past the side call's short timeout.
    if not lm_kwargs.get("reasoning_effort") and not reasoning_off:
        # Auto and the optimizer roles send no effort, which leaves an
        # opt-in thinker (Claude Haiku, the best-value default) not thinking.
        effort = default_effort_for(model_name)
        if effort:
            lm_kwargs["reasoning_effort"] = effort
    budget_route = lm_kwargs.pop(ROUTE_KEY, None)
    own_key_call = bool(lm_kwargs.pop(OWN_KEY_CALL, False)) and not budget_route
    _apply_managed_gateway(lm_kwargs)
    _translate_gateway_reasoning(lm_kwargs)
    if disable_cache:
        lm_kwargs["cache"] = False
        # ``cache=False`` only disables the client-side cache — the LiteLLM
        # proxy keeps its own Redis cache whose key ignores params like
        # ``reasoning``, so a user-facing turn could replay a stale cached
        # answer (and cached replays drop reasoning deltas entirely). The
        # body-level directive opts this request out server-side too.
        model = lm_kwargs.get("model")
        if isinstance(model, str) and model.startswith("litellm_proxy/"):
            body = lm_kwargs.get("extra_body")
            merged = dict(body) if isinstance(body, dict) else {}
            merged.setdefault("cache", {"no-cache": True})
            lm_kwargs["extra_body"] = merged
    if isinstance(budget_route, dict):
        lm_kwargs["model"] = f"litellm_proxy/{budget_route['model']}"
        lm_kwargs["base_url"] = app_env("APP_BUDGET_RELAY_URL", budget_route["url"])
        lm_kwargs["api_key"] = budget_route["token"]
        lm_kwargs.pop("api_base", None)
        if lm_kwargs.get("max_tokens") is None and lm_kwargs.get("max_completion_tokens") is None:
            # The relay prices every call up front and rejects one with no
            # output limit (SKY-217). Off the relay the provider default stays:
            # a fixed cap would undercut a direct Anthropic thinking budget.
            # dspy refuses an OpenAI reasoning model below 16000 and judges
            # that from the last segment of the model id, so ask it.
            reasoning = dspy_lm._is_openai_reasoning_model(lm_kwargs["model"])
            lm_kwargs["max_tokens"] = _OPENAI_REASONING_MAX_TOKENS if reasoning else _DEFAULT_REASONING_MAX_TOKENS
    try:
        language_model = (OwnKeyLM if own_key_call else MeteredLM)(**lm_kwargs)
    except ValueError as exc:
        raise ServiceError(f"Failed to build language model '{config.name}': {exc}") from exc

    language_model.budget_route = budget_route
    language_model.declared_model = config.name
    language_model.hosted_inference = hosted_inference
    return language_model


def _usage_total_tokens(usage: object) -> int | None:
    """Extract a non-negative total-token count from one history ``usage`` block.

    Args:
        usage: The ``usage`` value from a ``dspy.LM`` history entry — a mapping,
            a provider usage object, or ``None``.

    Returns:
        The entry's total token count, or ``None`` when ``usage`` carries no
        recognizable token fields.
    """
    if usage is None:
        return None
    get = usage.get if isinstance(usage, dict) else lambda key: getattr(usage, key, None)
    total = get("total_tokens")
    if isinstance(total, int | float) and total > 0:
        return int(total)
    parts = [int(p) for p in (get("prompt_tokens"), get("completion_tokens")) if isinstance(p, int | float)]
    return sum(parts) if parts else None


def total_tokens_from_history(*language_models: object) -> int | None:
    """Sum the total token usage recorded across one or more LMs.

    Prefers each LM's ``MeteredLM`` running aggregate; otherwise reads the
    ``usage`` block each stock ``dspy.LM`` stamps onto every ``history`` entry,
    summing ``total_tokens`` — or ``prompt_tokens + completion_tokens`` when a
    provider omits the total. This is the per-run token figure the billing
    worker meters to Stripe.

    Args:
        *language_models: LMs whose usage to total; ``None`` entries and LMs
            tracking neither form are skipped.

    Returns:
        The summed token count, or ``None`` when no usage information is present
        (e.g. mocked LMs in tests) so callers can tell "zero usage" apart from
        "usage not tracked" and skip metering rather than bill nothing.
    """
    total = 0
    found = False
    for language_model in language_models:
        totals = getattr(language_model, "usage_totals", None)
        if isinstance(totals, LmUsageTotals):
            if totals.total_found:
                total += totals.total_tokens
                found = True
            # A metered LM with recorded calls keeps no history; skipping the
            # fallback also guards against double-counting on a dspy line
            # that appends history outside the update_history hook.
            if totals.calls:
                continue
        history = getattr(language_model, "history", None)
        if not isinstance(history, list):
            continue
        for entry in history:
            tokens = _usage_total_tokens(entry.get("usage") if isinstance(entry, dict) else None)
            if tokens is not None:
                total += tokens
                found = True
    return total if found else None


def _usage_in_out_tokens(usage: object) -> tuple[int, int] | None:
    """Split one history ``usage`` block into ``(input, output)`` token counts.

    Returns ``prompt_tokens`` / ``completion_tokens`` when either is present.
    When a provider reports only a combined ``total_tokens``, the whole amount is
    attributed to input — the cheaper side — so the fallback under-charges output
    rather than inventing a split that over-bills. Returns ``None`` when the block
    carries no recognizable token fields.

    Args:
        usage: The ``usage`` value from a ``dspy.LM`` history entry — a mapping,
            a provider usage object, or ``None``.

    Returns:
        The ``(input_tokens, output_tokens)`` pair, or ``None`` when untracked.
    """
    if usage is None:
        return None
    get = usage.get if isinstance(usage, dict) else lambda key: getattr(usage, key, None)
    prompt = get("prompt_tokens")
    completion = get("completion_tokens")
    if isinstance(prompt, int | float) or isinstance(completion, int | float):
        in_tokens = int(prompt) if isinstance(prompt, int | float) and prompt > 0 else 0
        out_tokens = int(completion) if isinstance(completion, int | float) and completion > 0 else 0
        if in_tokens or out_tokens:
            return in_tokens, out_tokens
    total = get("total_tokens")
    if isinstance(total, int | float) and total > 0:
        return int(total), 0
    return None


def _field(container: object, key: str) -> object:
    """Read ``key`` from a usage mapping or provider usage object.

    Args:
        container: A dict, a LiteLLM usage object, or ``None``.
        key: The field name.

    Returns:
        The field's value, or ``None`` when absent.
    """
    if isinstance(container, Mapping):
        return container.get(key)
    return getattr(container, key, None)


def _count(value: object) -> int:
    """Coerce a token counter to a non-negative int, treating junk as zero.

    Args:
        value: A raw usage counter.

    Returns:
        The count, or ``0`` when missing, non-numeric or negative.
    """
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return 0
    return int(value)


def _usage_reported_cost(usage: object) -> float | None:
    """Return the provider cost OpenRouter reported for one call, in USD.

    For a BYOK call ``cost`` is only OpenRouter's fee, so the upstream model
    cost is added to recover the full price (as the protected dispatcher does).

    Args:
        usage: The call's ``usage`` block.

    Returns:
        The call's full provider cost, or ``None`` when it was not reported.
    """
    cost = _field(usage, "cost")
    if isinstance(cost, bool) or not isinstance(cost, int | float) or cost < 0:
        return None
    if _field(usage, "is_byok"):
        upstream = _field(_field(usage, "cost_details"), "upstream_inference_cost")
        if isinstance(upstream, bool) or not isinstance(upstream, int | float) or upstream < 0:
            return None
        return float(cost) + float(upstream)
    return float(cost)


def _usage_token_details(usage: object) -> tuple[int, int, int]:
    """Extract the cache-read, cache-write and reasoning token counts of one call.

    Reads the OpenAI-shaped ``*_tokens_details`` blocks OpenRouter returns, and
    the top-level Anthropic-style cache fields LiteLLM sets for native providers.

    Args:
        usage: The call's ``usage`` block.

    Returns:
        ``(cache_read_tokens, cache_write_tokens, reasoning_tokens)``.
    """
    prompt_details = _field(usage, "prompt_tokens_details")
    cache_read = _count(_field(prompt_details, "cached_tokens")) or _count(_field(usage, "cache_read_input_tokens"))
    cache_write = (
        _count(_field(prompt_details, "cache_write_tokens"))
        or _count(_field(prompt_details, "cache_creation_tokens"))
        or _count(_field(usage, "cache_creation_input_tokens"))
    )
    reasoning = _count(_field(_field(usage, "completion_tokens_details"), "reasoning_tokens"))
    return cache_read, cache_write, reasoning


_SUMMED_FIELDS = (
    "input_tokens",
    "output_tokens",
    "reported_cost_usd",
    "reported_input_tokens",
    "reported_output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "reported_cache_read_tokens",
    "reported_cache_write_tokens",
    "reported_reasoning_tokens",
)


def model_usages_from_history(*language_models: object) -> list[ModelUsage] | None:
    """Aggregate priced-usage rows per model across LMs, with reported costs.

    Like :func:`usage_by_model_from_history`, but keeps the provider-reported
    cost and the cache and reasoning token counts that exact pricing needs.

    Args:
        *language_models: LMs whose usage to total; ``None`` entries and LMs
            tracking neither form are skipped.

    Returns:
        One :class:`ModelUsage` per model, or ``None`` when no usage
        information is present anywhere.
    """
    by_model: dict[str, LmUsageTotals] = {}
    found = False
    for language_model in language_models:
        model = getattr(language_model, "model", None) or "unknown"
        totals = getattr(language_model, "usage_totals", None)
        if isinstance(totals, LmUsageTotals):
            if totals.split_found:
                accumulator = by_model.setdefault(model, LmUsageTotals())
                with _USAGE_LOCK:
                    for name in _SUMMED_FIELDS:
                        setattr(accumulator, name, getattr(accumulator, name) + getattr(totals, name))
                accumulator.split_found = True
                found = True
            # Same skip rationale as total_tokens_from_history.
            if totals.calls:
                continue
        history = getattr(language_model, "history", None)
        if not isinstance(history, list):
            continue
        for entry in history:
            usage = entry.get("usage") if isinstance(entry, dict) else None
            split = _usage_in_out_tokens(usage)
            if split is None:
                continue
            by_model.setdefault(model, LmUsageTotals()).add_split(usage, split)
            found = True
    if not found:
        return None
    return [totals.model_usage(model) for model, totals in by_model.items()]


class ReportedUsage(NamedTuple):
    """What the providers reported for all calls of some LMs; ``None`` when one call left the value out."""

    cached_input_tokens: int | None
    reasoning_tokens: int | None
    cost_usd: float | None


def reported_usage(*language_models: object) -> ReportedUsage:
    """Total the values that a provider may leave out, without ever showing a part as the total.

    Args:
        *language_models: LMs whose usage to total; LMs that made no call add nothing.

    Returns:
        The totals. Every value is ``None`` when no LM made a call.
    """
    all_totals: list[LmUsageTotals] = []
    for language_model in language_models:
        totals = getattr(language_model, "usage_totals", None)
        if isinstance(totals, LmUsageTotals) and totals.calls:
            all_totals.append(totals)
            continue
        history = getattr(language_model, "history", None)
        for entry in history if isinstance(history, list) else ():
            usage = entry.get("usage") if isinstance(entry, dict) else None
            split = _usage_in_out_tokens(usage)
            call = LmUsageTotals(calls=1)
            if split is None:
                call.note_missing(None)
            else:
                call.add_split(usage, split)
            all_totals.append(call)
    if not all_totals:
        return ReportedUsage(None, None, None)
    with _USAGE_LOCK:
        return ReportedUsage(
            None
            if any(t.calls_without_cache_read for t in all_totals)
            else sum(t.cache_read_tokens + t.reported_cache_read_tokens for t in all_totals),
            None
            if any(t.calls_without_reasoning for t in all_totals)
            else sum(t.reasoning_tokens + t.reported_reasoning_tokens for t in all_totals),
            None if any(t.calls_without_cost for t in all_totals) else sum(t.reported_cost_usd for t in all_totals),
        )


def usage_by_model_from_history(*language_models: object) -> dict[str, tuple[int, int]] | None:
    """Aggregate per-model ``(input, output)`` token usage across LMs' histories.

    The per-model companion to :func:`total_tokens_from_history`: it keys usage
    by each ``dspy.LM``'s ``model`` id and preserves the input/output split that
    per-model pricing needs, folding several LMs on the same model together.
    Prefers the ``MeteredLM`` aggregate, falling back to history entries.
    Stays billing-agnostic — it returns plain token counts, leaving the
    cost conversion to :mod:`core.billing.pricing`.

    Args:
        *language_models: LMs whose usage to total; ``None`` entries and LMs
            tracking neither form are skipped. An LM with no ``model``
            attribute buckets under ``"unknown"``.

    Returns:
        A ``model id → (input_tokens, output_tokens)`` mapping, or ``None`` when
        no usage information is present anywhere — mirroring
        :func:`total_tokens_from_history` so callers can tell "zero usage" from
        "usage not tracked" and skip charging rather than bill nothing.
    """
    by_model: dict[str, list[int]] = {}
    found = False
    for language_model in language_models:
        model = getattr(language_model, "model", None) or "unknown"
        totals = getattr(language_model, "usage_totals", None)
        if isinstance(totals, LmUsageTotals):
            if totals.split_found:
                accumulator = by_model.setdefault(model, [0, 0])
                accumulator[0] += totals.input_tokens
                accumulator[1] += totals.output_tokens
                found = True
            # Same skip rationale as total_tokens_from_history.
            if totals.calls:
                continue
        history = getattr(language_model, "history", None)
        if not isinstance(history, list):
            continue
        for entry in history:
            split = _usage_in_out_tokens(entry.get("usage") if isinstance(entry, dict) else None)
            if split is None:
                continue
            accumulator = by_model.setdefault(model, [0, 0])
            accumulator[0] += split[0]
            accumulator[1] += split[1]
            found = True
    if not found:
        return None
    return {model: (in_out[0], in_out[1]) for model, in_out in by_model.items()}


# Shared with deploy/litellm/custom_callbacks.py, which patches the same handler.
_SERVED_MODEL_PATCH_FLAG = "_skynet_served_model_patch"
_PROVIDER_PATCH_FLAG = "_skynet_provider_patch"


def canonical_model_id(model: str) -> str:
    """Strip the managed-gateway transport prefix off a model id.

    LMs built for the proxy report ``litellm_proxy/<catalog id>`` while the
    scorer ledger and the pricing table use the bare catalog id, so the same
    model would otherwise surface under two spellings.

    Args:
        model: Model id as an LM reports it.

    Returns:
        The catalog-shaped id (``google/gemini-3-flash-preview``).
    """
    return model.removeprefix("litellm_proxy/")


def install_openrouter_served_model_patch() -> None:
    """Make LiteLLM streams report the model OpenRouter actually served.

    LiteLLM's ``CustomStreamWrapper`` overwrites every streamed chunk's
    ``model`` with the request id, discarding the concrete model OpenRouter's
    Auto Router names in its raw SSE chunks. Adopt the provider-reported
    model for openrouter calls — the same special-case LiteLLM already ships
    for Azure — so ``lm.history`` records the served model under
    ``response_model`` instead of echoing the router's own id. Idempotent;
    called once from ``create_app``.
    """
    if CustomStreamWrapper is None:
        logger.warning("litellm streaming internals moved; served-model reveal disabled")
        return
    handler = CustomStreamWrapper.handle_openai_chat_completion_chunk
    if getattr(handler, _SERVED_MODEL_PATCH_FLAG, False):
        return

    def _adopting_handler(self, chunk):
        """Adopt the provider-reported model before normal chunk handling."""
        served = getattr(chunk, "model", None)
        # Every platform call is an OpenRouter slug — reached directly
        # (provider "openrouter") or through the managed LiteLLM proxy, which
        # surfaces as an openai-compatible passthrough whose requested model
        # keeps the "openrouter/" marker. The proxy forwards the Auto Router's
        # concrete pick via deploy/litellm/custom_callbacks.py.
        provider = getattr(self, "custom_llm_provider", None)
        requested = getattr(self, "model", None)
        if served and (
            provider in ("openrouter", "litellm_proxy") or (isinstance(requested, str) and "openrouter/" in requested)
        ):
            self.model = served
        return handler(self, chunk)

    setattr(_adopting_handler, _SERVED_MODEL_PATCH_FLAG, True)
    CustomStreamWrapper.handle_openai_chat_completion_chunk = _adopting_handler


def install_openrouter_provider_patch() -> None:
    """Make LiteLLM streams keep the provider that OpenRouter names in each chunk.

    LiteLLM's OpenRouter chunk parser drops the ``provider`` field, but keeps it
    on a reply that did not stream. The exact context count reads it: a chat
    goes to a vendor's count endpoint only when that vendor served the chat
    (SKY-1333). The proxy has the same patch in
    ``deploy/litellm/custom_callbacks.py``. Idempotent; called once from
    ``create_app``.
    """
    if OpenRouterChatCompletionStreamingHandler is None:
        logger.warning("litellm openrouter internals moved; exact context counts disabled")
        return
    parser = OpenRouterChatCompletionStreamingHandler.chunk_parser
    if getattr(parser, _PROVIDER_PATCH_FLAG, False):
        return

    def _provider_keeping_parser(self, chunk):
        """Parse the chunk, and copy its provider to the parsed chunk."""
        parsed: Any = parser(self, chunk)
        provider = chunk.get("provider")
        if isinstance(provider, str):
            parsed.provider = provider
        return parsed

    setattr(_provider_keeping_parser, _PROVIDER_PATCH_FLAG, True)
    OpenRouterChatCompletionStreamingHandler.chunk_parser = _provider_keeping_parser


def served_model_from(language_model: object) -> str | None:
    """Concrete model that answered ``language_model``'s latest call, if newsworthy.

    Reads the last ``lm.history`` entry and returns its provider-reported
    ``response_model`` only when it differs from the requested id — i.e. an
    auto-routed call resolved to a concrete model. Explicit picks and
    providers that merely echo the request return ``None`` (LiteLLM strips
    the transport prefix, so a bare suffix echo is not news either).

    Args:
        language_model: A ``dspy.LM``-like object — either a ``MeteredLM``
            (which drops history but stashes the last call's model ids) or a
            stock LM with a ``history`` list.

    Returns:
        The served model id, or ``None`` when there is nothing to reveal.
    """
    served = getattr(language_model, "last_response_model", None)
    requested = getattr(language_model, "last_request_model", None)
    if not served:
        history = getattr(language_model, "history", None)
        if not history:
            return None
        entry = history[-1]
        if not isinstance(entry, dict):
            return None
        served = entry.get("response_model")
        requested = entry.get("model")
    if not served or not isinstance(served, str):
        return None
    if served == requested:
        return None
    if isinstance(requested, str) and requested.endswith(f"/{served}"):
        return None
    return served
