"""Dispatch bounded model attempts and reconcile provider-reported dollar usage."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Protocol
from uuid import uuid4

import httpx

from .budgets import BudgetInsufficientError
from .byok_upstreams import OPENROUTER, ProviderUpstream, bearer_headers
from .data_policy import DataPolicy, apply_data_policy
from .model_batch import BatchCollector
from .model_terms import excluded_from_managed, managed_model_refusal
from .openrouter_float import notify_managed_refusal
from .openrouter_quotes import (
    PricedRequest,
    fetch_endpoint_prices,
    price_decision_request,
    price_embedding_request,
    price_text_request,
    request_content,
)
from .operation_pricing import (
    ChargePolicy,
    OperationQuote,
    UnpricedOperationError,
    exact_nonnegative,
    json_fingerprint,
    operation_quote,
)
from .responses_adapter import price_responses_request, responses_failure, responses_receipt
from .runtime import AdmissionPendingError, BudgetRuntime, PaidResult, UsagePendingError
from .usage_tags import BOX_KEY, FOR_BOX_KEY, header_tags

MODEL_ATTEMPT_HEADER = "x-app-model-attempt-id"

logger = logging.getLogger(__name__)
_BYOK_DEFAULT_MAX_TOKENS = 4000

# Provider answers that move a call to the route's next candidate (SKY-959):
# the key was refused (auth), is out of quota, or is rate limited. Any other
# answer, including a stream that broke midway (502), is the call's answer.
SWITCH_STATUSES = frozenset({401, 402, 403, 429})

# How long a route answers a funds refusal locally instead of asking OpenRouter
# again. The SDK retries every failure, and a drained account refuses each
# retry the same way, so the retries are cut off here rather than re-sent.
FUNDS_REFUSAL_HOLD_SECONDS = 60.0

# OpenRouter can answer a generation lookup with 404 for a short time after the
# answer ends, while it still indexes the bill, and a Responses stream can carry
# no cost. settle() asks again after each delay before it holds the call for the
# reconciler (SKY-657). The lookup has its own short httpx timeout, because the
# dispatch client allows a long model answer. httpx applies it to each connect
# and each read step, not to the whole lookup: four lookups that time out on
# read add about 44 seconds with the delays, and a slow connect plus a slow
# read, or a slow-drip answer, can take longer.
GENERATION_LOOKUP_DELAYS = (0.5, 1.0, 2.0)
GENERATION_LOOKUP_TIMEOUT_SECONDS = 10.0

# OpenRouter's /generation accepts only this id shape (API reference,
# getGeneration). A Responses answer names itself ``resp_...``, so a lookup by
# that id can never find a bill, and asking again only delays the hold (SKY-664).
GENERATION_ID = re.compile(r"gen-[0-9A-Za-z-]{1,124}")

# Responses usage may omit ``is_byok``, and then a cost with an upstream share
# is ambiguous. This opt-in adds ``openrouter_metadata``, whose ``is_byok`` the
# API reference marks as required (SKY-664).
_METADATA_HEADER = {"X-OpenRouter-Metadata": "enabled"}

FUNDS_BUSY = "provider_budget_busy"
MANAGED_FUNDS_EXHAUSTED = "managed_funds_exhausted"
BYOK_FUNDS_EXHAUSTED = "byok_funds_exhausted"

# Anthropic caches a prompt prefix only up to an explicit breakpoint; OpenAI,
# Gemini and DeepSeek cache on their own. Optimizers resend the same system
# prompt and demos for every example, so marking them turns repeats into reads
# at a tenth of the input price.
_EPHEMERAL = {"type": "ephemeral"}


class GenerationNotFoundError(UsagePendingError):
    """Report that OpenRouter's generation lookup answered HTTP 404 for a returned call.

    OpenRouter can answer 404 while it still indexes a bill (SKY-657), so this
    error releases nothing. The reconciliation sweep gives the hold a shorter
    grace window that counts from the call's return.
    """


class ByteStream(Protocol):
    """Yield the rest of an answer; ``close`` frees it even when nothing was read."""

    def __iter__(self) -> Iterator[bytes]:
        """Return the iterator over the chunks."""
        ...

    def close(self) -> None:
        """Free the stream and its upstream connection."""
        ...


@dataclass(frozen=True)
class ModelHTTPResult:
    """Retain the protocol response without putting generated text in the billing ledger."""

    status: int
    content_type: str
    body: bytes
    # Only an MCP relay answer carries these: its session header, and a GET
    # event stream that goes on after ``body``.
    headers: tuple[tuple[str, str], ...] = ()
    stream: ByteStream | None = field(default=None, compare=False)


def funds_refusal(managed: bool, retry_after: str | None) -> tuple[bytes, float]:
    """Explain an OpenRouter 402 and say how long to hold it.

    OpenRouter answers 402 for three different causes: an account out of
    credits, a key at its spend limit, and a request held back while in-flight
    spend settles. Only the last carries ``Retry-After``, and only that one
    clears on its own.

    Args:
        managed: Whether the platform's key made the call, rather than the
            user's own OpenRouter key.
        retry_after: The response's ``Retry-After`` header, if any.

    Returns:
        The relay error body and the seconds to answer it locally.
    """
    wait = None
    if retry_after is not None:
        try:
            wait = max(1.0, min(float(retry_after), FUNDS_REFUSAL_HOLD_SECONDS))
        except ValueError:
            wait = None
    if wait is not None:
        code = FUNDS_BUSY
        message = f"The model provider is holding spend while earlier requests settle. Retry in {wait:.0f} seconds."
    elif managed:
        code = MANAGED_FUNDS_EXHAUSTED
        message = (
            "The managed model provider refused this request for lack of funds. It was not charged, and "
            "your balance is untouched. The team has been alerted; try again shortly."
        )
    else:
        code = BYOK_FUNDS_EXHAUSTED
        message = (
            "Your OpenRouter account or key has run out of credits. Add credits on OpenRouter or raise "
            "the key's limit, then retry."
        )
    body = json.dumps({"error": {"type": code, "message": message}}).encode()
    return body, wait if wait is not None else FUNDS_REFUSAL_HOLD_SECONDS


def response_usage(body: bytes, content_type: str) -> tuple[str | None, dict[str, Any] | None]:
    """Extract actual usage from either JSON or the final OpenAI/Anthropic SSE event.

    Args:
        body: Complete provider response bytes from the trusted HTTP client.
        content_type: Provider response content type.

    Returns:
        Generation identity and the most recent usage block, if reported.
    """
    if "text/event-stream" in content_type:
        events = []
        for line in body.decode("utf-8").splitlines():
            if line.startswith("data:") and line[5:].strip() != "[DONE]":
                try:
                    events.append(json.loads(line[5:].strip()))
                except ValueError:
                    continue
    else:
        try:
            events = [json.loads(body)]
        except ValueError:
            return None, None
    identity = None
    usage = None
    for event in events:
        if not isinstance(event, dict):
            continue
        message = event.get("message")
        if isinstance(message, dict):
            identity = message.get("id") or identity
            if isinstance(message.get("usage"), dict):
                usage = {**(usage or {}), **message["usage"]}
        identity = event.get("id") or identity
        if isinstance(event.get("usage"), dict):
            usage = {**(usage or {}), **event["usage"]}
    return identity if isinstance(identity, str) else None, usage


def generation_charge(record: Mapping[str, Any]) -> Decimal | None:
    """Count an external upstream bill only when the provider identifies a BYOK generation.

    Args:
        record: Exact generation metadata returned by the trusted provider.

    Returns:
        Actual combined provider USD, or None while its billing scope is ambiguous.
    """
    if record.get("total_cost") is None:
        return None
    charge = exact_nonnegative(record["total_cost"])
    byok = record.get("is_byok")
    upstream = record.get("upstream_inference_cost")
    if byok is True:
        return charge + exact_nonnegative(upstream) if upstream is not None else None
    if byok is False or upstream in {None, 0, "0"}:
        return charge
    return None


def usage_charge(usage: Mapping[str, Any]) -> Decimal | None:
    """Use a final usage receipt only when it describes the complete provider charge."""
    if usage.get("cost") is None:
        return None
    details = usage.get("cost_details") or {}
    if not isinstance(details, Mapping):
        return None
    return generation_charge(
        {
            "total_cost": usage["cost"],
            "is_byok": usage.get("is_byok"),
            "upstream_inference_cost": details.get("upstream_inference_cost"),
        }
    )


def response_complete(body: bytes, content_type: str, finish_reason_ends: bool = False) -> bool:
    """Require a terminal protocol marker before treating streamed usage as final.

    Args:
        body: Raw provider response.
        content_type: Provider response content type.
        finish_reason_ends: Also accept a chunk with a ``finish_reason``. BYOK
            providers bill the user directly, and not every OpenAI-compatible
            provider promises a closing ``[DONE]`` line.

    Returns:
        Whether the response reached its end.
    """
    if "text/event-stream" not in content_type:
        return True
    for line in body.decode("utf-8", errors="replace").splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return True
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "message_stop":
            return True
        if (
            finish_reason_ends
            and isinstance(event, dict)
            and isinstance(event.get("choices"), list)
            and any(isinstance(choice, dict) and choice.get("finish_reason") for choice in event["choices"])
        ):
            return True
    return False


def _has_text(message: Any) -> bool:
    """Tell whether a chat message can hold a prompt-cache breakpoint.

    Args:
        message: One chat message.

    Returns:
        True for a system, user or assistant message whose content is a
        non-empty string or ends with a text part.
    """
    if not isinstance(message, dict) or message.get("role") not in ("system", "user", "assistant"):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return bool(content)
    return (
        isinstance(content, list)
        and bool(content)
        and isinstance(content[-1], dict)
        and content[-1].get("type") == "text"
    )


def mark_prompt_cache(path: str, body: dict[str, Any]) -> dict[str, Any]:
    """Mark the shared prefix of an Anthropic chat request as cacheable.

    Places a breakpoint on the last system message and on the message just
    before the final turn, which covers the instructions and few-shot demos an
    optimizer repeats across examples. Prefixes below the provider minimum are
    silently not cached and cost nothing extra.

    Args:
        path: Protocol path of the request.
        body: Final request body; left untouched unless it is eligible.

    Returns:
        The body, or a copy carrying ``cache_control`` breakpoints.
    """
    messages = body.get("messages")
    if (
        path != "/chat/completions"
        or not str(body.get("model", "")).startswith("anthropic/")
        or not isinstance(messages, list)
        or any(
            isinstance(part, dict) and "cache_control" in part
            for message in messages
            if isinstance(message, dict) and isinstance(message.get("content"), list)
            for part in message["content"]
        )
    ):
        return body
    marked = [dict(message) if isinstance(message, dict) else message for message in messages]
    targets = {
        index for index, message in enumerate(marked) if isinstance(message, dict) and message.get("role") == "system"
    }
    targets = {max(targets)} if targets else set()
    if len(marked) >= 3:
        targets.add(len(marked) - 2)
    for index in targets:
        message = marked[index]
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str) and content:
            message["content"] = [{"type": "text", "text": content, "cache_control": _EPHEMERAL}]
        elif (
            isinstance(content, list)
            and content
            and isinstance(content[-1], dict)
            and content[-1].get("type") == "text"
        ):
            message["content"] = [*content[:-1], {**content[-1], "cache_control": _EPHEMERAL}]
    return {**body, "messages": marked}


def mark_lm_prompt_cache(lm_model: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark the shared prefix of a chat call that a LiteLLM LM sends to the managed gateway or OpenRouter.

    The dispatcher marks only the requests it relays. An agent turn's
    ``dspy.LM`` calls the managed gateway (``litellm_proxy/``) or OpenRouter
    (``openrouter/``) itself, so it marks its messages here. Every other
    route, such as a native Anthropic key or a custom endpoint, stays
    unmarked, as in the dispatcher.

    The breakpoints follow the dispatcher's rule, the last system message
    and the message before the final turn, with one change: an agent's tool
    step ends with a text-less tool call and its result, so the second
    breakpoint goes back to the nearest earlier message with text. Tool
    messages and text-less messages never get one, and a call never gets
    more than two, well below Anthropic's limit of four. The dispatcher's
    own rule stays as it is for its other callers.

    Args:
        lm_model: The model id as the LM sends it.
        messages: The chat messages of the call.

    Returns:
        ``messages``, or a copy with ``cache_control`` breakpoints for an Anthropic model.
    """
    model = lm_model.removeprefix("litellm_proxy/").removeprefix("openrouter/")
    if (
        model == lm_model
        or not model.startswith("anthropic/")
        or any(
            isinstance(part, dict) and "cache_control" in part
            for message in messages
            if isinstance(message, dict) and isinstance(message.get("content"), list)
            for part in message["content"]
        )
    ):
        return messages
    systems = [i for i, message in enumerate(messages) if isinstance(message, dict) and message.get("role") == "system"]
    targets = {systems[-1]} if systems else set()
    if len(messages) >= 3:
        turn = next((i for i in range(len(messages) - 2, -1, -1) if _has_text(messages[i])), None)
        if turn is not None:
            targets.add(turn)
    marked = list(messages)
    for index in targets:
        if not _has_text(marked[index]):
            continue
        content = marked[index]["content"]
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        marked[index] = {**marked[index], "content": [*content[:-1], {**content[-1], "cache_control": _EPHEMERAL}]}
    return marked


def data_policy_refusal(model: str, policy: DataPolicy) -> bytes:
    """Explain a routing refusal in terms of the user's setting, not the platform's OpenRouter account.

    Args:
        model: The model no permitted provider serves.
        policy: The setting that excluded every provider.

    Returns:
        A relay error body the SDK surfaces like a provider error.
    """
    scope = "zero-data-retention" if policy == "zdr" else "no-training, no-retention"
    message = (
        f"No provider for {model} meets your model data privacy setting ({scope} providers only). "
        "Choose another model, or change Model data privacy in Settings."
    )
    return json.dumps({"error": {"type": "data_policy_unavailable", "message": message}}).encode()


def batch_rates(quote: OperationQuote) -> tuple[Decimal, Decimal]:
    """Read the quoted prompt and completion list prices used to share a batch bill.

    Args:
        quote: The request's reservation quote, carrying its endpoint prices.

    Returns:
        Prompt and completion USD per token, zero when the quote lacks them.
    """
    endpoints = quote.price_snapshot.get("endpoints") or [{}]
    pricing = endpoints[0].get("pricing") or {}
    if isinstance(pricing, list):
        pricing = pricing[0] if pricing else {}
    return exact_nonnegative(pricing.get("prompt", "0")), exact_nonnegative(pricing.get("completion", "0"))


def _fallback_output_limit(request: Mapping[str, Any], catalog: Mapping[str, Any]) -> int:
    """Return the output limit for a managed chat or Messages call that has none.

    A guest may send a chat call with no output limit: a BYOK route accepts
    it, and the sandbox ``llm()`` helper never sends one. The managed route
    prices an upper bound and refuses such a call, so it would never answer
    (SKY-959). A small fixed limit would cut a long or reasoning answer short.
    The largest limit would pin the call to the endpoints that allow it, and
    the owner's data policy or routing can refuse those. So the call gets the
    smallest verified maximum of the selected endpoints: every endpoint stays
    eligible, and the hold covers that limit. Only a catalog with no verified
    maximum gets the BYOK Messages default.

    Args:
        request: The call's body, with its provider routing.
        catalog: The model's verified endpoint prices and limits.

    Returns:
        The output limit.
    """
    routing = request.get("provider") or {}
    if not isinstance(routing, Mapping):
        return _BYOK_DEFAULT_MAX_TOKENS
    selected, ignored = set(routing.get("only") or []), set(routing.get("ignore") or [])
    limits = []
    for endpoint in catalog.get("endpoints") or []:
        tag = endpoint.get("tag")
        names = {tag, endpoint.get("provider_name"), str(tag).split("/")[0]}
        if (selected and not selected.intersection(names)) or ignored.intersection(names):
            continue
        maximum = endpoint.get("max_completion_tokens")
        if isinstance(maximum, int) and not isinstance(maximum, bool) and maximum > 0:
            limits.append(maximum)
    return min(limits, default=_BYOK_DEFAULT_MAX_TOKENS)


class ProviderDispatcher:
    """Keep credentials and the spending ledger outside optimizer-controlled code."""

    def __init__(
        self,
        runtime: BudgetRuntime,
        *,
        api_key: str,
        model: str,
        role: str,
        policy: ChargePolicy,
        client: httpx.Client,
        batch: BatchCollector | None = None,
        data_policy: DataPolicy | None = None,
        embeddings: bool = False,
        upstream: ProviderUpstream = OPENROUTER,
        provider_routing: Mapping[str, Any] | None = None,
    ) -> None:
        """Bind one model role to a trusted transport and pricing policy.

        Args:
            runtime: Shared setup or run spending authority.
            api_key: Managed or account-owned OpenRouter credential, never exposed to guests.
            model: Exact model slug permitted for this role.
            role: Task, judge, or optimization attribution.
            policy: The approved model charge and external-cost scope.
            client: Non-retrying HTTP client with an enforced request timeout.
            batch: Economy-mode collector; managed chat calls then wait for an
                OpenRouter batch at half price instead of answering directly.
            data_policy: The owner's provider privacy setting, forced onto every
                request; ``None`` leaves BYOK routing to the caller's own account.
            embeddings: Serve only ``/embeddings`` for an embeddings model,
                instead of the chat protocols.
            upstream: Fixed provider endpoint and permitted protocols.
            provider_routing: The owner's OpenRouter ``provider`` body for this
                model, forced onto every chat request (SKY-961).
        """
        self.runtime = runtime
        if upstream != OPENROUTER and policy.kind != "byok_model":
            raise UnpricedOperationError("Only BYOK routes can use a non-OpenRouter provider.")
        if provider_routing and (upstream != OPENROUTER or embeddings):
            raise UnpricedOperationError(
                "Provider routing works only on OpenRouter chat routes.", code="submission.byok_route_unsupported"
            )
        self._api_key = api_key
        self.model = model
        self.role = role
        self.policy = policy
        self._client = client
        self._attempt_quotes: dict[tuple[str, str, int], tuple[str, PricedRequest]] = {}
        self._refusal: tuple[bytes, float] | None = None
        self._batch = batch if upstream == OPENROUTER else None
        self._data_policy = data_policy if upstream == OPENROUTER else None
        self.embeddings = embeddings
        self.upstream = upstream
        self._provider_routing = dict(provider_routing) if provider_routing else None
        # The role's next candidates, in order: other BYOK keys or the managed
        # route. ModelGateway.register sets them once every candidate is built.
        self.fallbacks: tuple[ProviderDispatcher, ...] = ()

    def dispatch(
        self,
        path: str,
        request: Mapping[str, Any],
        *,
        operation_key: str | None = None,
        attempt: int = 0,
        protocol_headers: Mapping[str, str] | None = None,
    ) -> ModelHTTPResult:
        """Send one request, moving to the next candidate while a candidate refuses it.

        Each candidate is its own paid attempt: a refused attempt releases its
        hold, and the attempt that answers is charged at its own route's price.

        Args:
            path: Chat completions, Anthropic messages, Responses, embeddings, or managed decisions path.
            request: Fully resolved SDK body including final token and tool settings.
            operation_key: Optional stable physical-attempt identity for a transport replay.
            attempt: Physical retry number within a stable logical operation.
            protocol_headers: Non-secret Anthropic protocol version or beta headers.

        Returns:
            The first answer that is not a switch status, or the last refusal.

        Raises:
            ValueError: An error on any candidate that is not a refusal, also
                after earlier candidates refused; or the first refusal when no
                candidate answered.
            httpx.HTTPError: A transport error on any candidate.
            BudgetReached: In a run, when a candidate refused on the budget or
                the funds and no candidate answered, or every answer was a
                401, 402 or 403.
            UsagePendingError: When covered work did not settle in time and no
                candidate answered.
        """
        routes = (self, *self.fallbacks)
        if len(routes) > 1:
            # The scope check runs before any candidate, so a request that this
            # route cannot serve never moves to a candidate that could.
            self._check_scope(path, request)
        result: ModelHTTPResult | None = None
        first_error: Exception | None = None
        budget_error: BudgetInsufficientError | None = None
        statuses: list[int] = []
        # One deadline for all candidates, so covered work holds the call once.
        deadline = time.monotonic() + self.runtime.wait_timeout if len(routes) > 1 else None
        for index, candidate in enumerate(routes):
            if result is not None and result.status not in SWITCH_STATUSES:
                break
            routed = request if index == 0 else {**request, "model": candidate.model}
            try:
                answer = candidate._dispatch_once(
                    path,
                    routed,
                    operation_key=(
                        f"{operation_key}:fallback:{index - 1}"
                        if index and operation_key is not None
                        else operation_key
                    ),
                    attempt=attempt,
                    protocol_headers=protocol_headers,
                    latch=len(routes) == 1,
                    deadline=deadline,
                )
            except AdmissionPendingError:
                # Nothing was sent, so an earlier answer stays the guest's answer.
                if result is not None:
                    break
                raise
            except (ValueError, httpx.HTTPError) as error:
                # One rule (SKY-959): a refusal moves the call on, like a 402
                # from the provider, and a real error ends it. A refusal is a
                # budget hold that does not fit (funds or limit, also after
                # covered work settles), or a later candidate that cannot price the call.
                # A key's pricing error on route 0 means the request itself is
                # bad. A managed route 0 (every key is a fallback key) can refuse
                # what a key serves, such as a slug with no managed twin or a call
                # with no output limit, so its pricing error is a refusal too.
                # A transport or ledger error always reaches the guest, so an
                # earlier refusal never hides it. The code after the loop
                # decides between the last refusal answer, the first refusal
                # and a stop of the run.
                refusal = isinstance(error, BudgetInsufficientError) or (
                    isinstance(error, UnpricedOperationError)
                    and (index > 0 or candidate.policy.kind == "managed_model")
                )
                if len(routes) == 1 or not refusal:
                    raise
                logger.warning("Skipping a %s route candidate for %s: %s", self.role, self.model, error)
                first_error = first_error or error
                if isinstance(error, BudgetInsufficientError):
                    budget_error = budget_error or error
                continue
            result = answer
            statuses.append(answer.status)
        # A run stops on a budget refusal unless a candidate gave an answer
        # that may change: a 429 clears, but a 401, 402 or 403 repeats on
        # every call, so returning it would only loop until the run times out.
        if result is not None and (
            result.status not in SWITCH_STATUSES
            or budget_error is None
            or 429 in statuses
            or self.runtime.phase == "setup"
        ):
            return result
        if budget_error is not None:
            stop = self.runtime.latch_refusal(budget_error)
            if stop is budget_error:
                raise stop
            raise stop from budget_error
        raise first_error or UnpricedOperationError("No route candidate answered this request.")

    def _paths(self) -> set[str]:
        """Return the API paths this route serves.

        Returns:
            The permitted paths for this route's upstream, policy and kind.
        """
        paths = {"/embeddings"} if self.embeddings and self.upstream.embeddings else set(self.upstream.paths)
        if self.embeddings and not self.upstream.embeddings:
            paths = set()
        if not self.embeddings and self.policy.kind == "managed_model" and self.upstream == OPENROUTER:
            paths.update({"/messages", "/decisions"})
        return paths

    def _check_scope(self, path: str, request: Mapping[str, Any]) -> None:
        """Refuse a request for another model or an API path this route does not serve.

        Args:
            path: The requested API path.
            request: The request body.

        Raises:
            UnpricedOperationError: When the path or model is outside this route.
        """
        if path not in self._paths() or request.get("model") != self.model:
            raise UnpricedOperationError(
                "This scoped route cannot dispatch a different model or API operation.",
                code="submission.byok_route_unsupported",
            )

    def _dispatch_once(
        self,
        path: str,
        request: Mapping[str, Any],
        *,
        operation_key: str | None = None,
        attempt: int = 0,
        protocol_headers: Mapping[str, str] | None = None,
        latch: bool = True,
        deadline: float | None = None,
    ) -> ModelHTTPResult:
        """Send one request on this route only, after its attempt is fully reserved.

        Args:
            path: Chat completions, Anthropic messages, Responses, embeddings, or managed decisions path.
            request: Fully resolved SDK body including final token and tool settings.
            operation_key: Optional stable physical-attempt identity for a transport replay.
            attempt: Physical retry number within a stable logical operation.
            protocol_headers: Non-secret Anthropic protocol version or beta headers.
            latch: Let a budget refusal stop the run; see ``BudgetRuntime.reserve``.
            deadline: When waiting for covered work stops; see ``BudgetRuntime.reserve``.

        Returns:
            Provider response after its actual charge is settled or held for reconciliation.
        """
        self._check_scope(path, request)
        if self.policy.kind == "managed_model" and excluded_from_managed(self.model):
            return ModelHTTPResult(403, "application/json", managed_model_refusal(self.model))
        if self._refusal is not None:
            body, until = self._refusal
            if time.monotonic() < until:
                return ModelHTTPResult(402, "application/json", body)
            self._refusal = None
        request_identity = json_fingerprint({"body": dict(request), "headers": dict(protocol_headers or {})})
        attempt_key = (path, operation_key, attempt) if operation_key is not None else None
        cached = self._attempt_quotes.get(attempt_key) if attempt_key is not None else None
        if cached is not None:
            if cached[0] != request_identity:
                raise UnpricedOperationError("A model attempt identity cannot be reused for a different request.")
            priced = cached[1]
        else:
            routed = dict(request)
            if self._provider_routing is not None:
                # Guest code (proposer CLIs, scorers) builds its own bodies, so the owner's
                # routing replaces any guest provider field here, before the quote (SKY-961).
                routed["provider"] = dict(self._provider_routing)
            if self._data_policy is not None:
                routed = apply_data_policy(routed, self._data_policy)
            if self.upstream.slug == "openrouter":
                routed = mark_prompt_cache(path, routed)
            if self.policy.kind != "byok_model":
                try:
                    catalog = fetch_endpoint_prices(self.model, client=self._client)
                except httpx.HTTPStatusError as error:
                    # OpenRouter answers 404 for a slug it does not list, such as a
                    # BYOK name with no managed twin. That is a pricing refusal, so
                    # a later route candidate moves on (SKY-959).
                    if error.response.status_code != 404:
                        raise
                    raise UnpricedOperationError("OpenRouter lists no prices for this model.") from error
                # A managed chat or Messages call with no output limit gets one, so the
                # pricer can bound its hold. This covers a lone managed route too, such
                # as the judge behind the sandbox llm() helper, which sends no limit.
                if (
                    path in {"/chat/completions", "/messages"}
                    and "max_tokens" not in routed
                    and "max_completion_tokens" not in routed
                ):
                    routed["max_tokens"] = _fallback_output_limit(routed, catalog)
                pricer = {
                    "/responses": price_responses_request,
                    "/embeddings": price_embedding_request,
                    "/decisions": price_decision_request,
                }
                priced = pricer.get(path, price_text_request)(routed, catalog, self.policy)
            else:
                if routed.get("n", 1) != 1 or routed.get("best_of", 1) != 1:
                    raise UnpricedOperationError("Multiple completions require independently reserved requests.")
                if path != "/embeddings":
                    if (
                        "max_tokens" in routed
                        and "max_completion_tokens" in routed
                        and routed["max_tokens"] != routed["max_completion_tokens"]
                    ):
                        raise UnpricedOperationError("Conflicting output token limits cannot authorize work.")
                    if path == "/messages" and "max_completion_tokens" in routed:
                        # Anthropic's Messages API rejects unknown top-level fields, so carry the
                        # caller's limit over to the one field it accepts.
                        routed["max_tokens"] = routed.pop("max_completion_tokens")
                    field = (
                        "max_output_tokens"
                        if path == "/responses"
                        else "max_tokens"
                        if path == "/messages"
                        else "max_completion_tokens"
                        if "max_completion_tokens" in routed
                        else "max_tokens"
                    )
                    if path == "/messages" and field not in routed:
                        routed[field] = _BYOK_DEFAULT_MAX_TOKENS
                    limit = routed.get(field)
                    if field in routed and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
                        raise UnpricedOperationError("An explicit positive output token limit is required.")
                priced = PricedRequest(
                    routed,
                    operation_quote(
                        routed, Decimal(0), self.policy, {"provider": self.upstream.slug, "model": self.model}
                    ),
                )
            priced = replace(
                priced,
                quote=replace(
                    priced.quote,
                    price_snapshot={
                        **priced.quote.price_snapshot,
                        "credential_fingerprint": json_fingerprint(self._api_key),
                    },
                ),
            )
            if attempt_key is not None:
                self._attempt_quotes[attempt_key] = (request_identity, priced)
        physical_key = operation_key or str(uuid4())
        tags = header_tags(protocol_headers)
        started = time.monotonic()
        headers = {"Content-Type": "application/json", **dict(self.upstream.extra_headers)}
        if self.upstream.auth == "x-api-key":
            headers["x-api-key"] = self._api_key
        else:
            headers.update(bearer_headers(self._api_key))
        if self.upstream == OPENROUTER and path == "/responses":
            headers.update(_METADATA_HEADER)
        headers.update(
            {
                name: value
                for name, value in (protocol_headers or {}).items()
                if self.upstream == OPENROUTER and name.lower() in {"anthropic-version", "anthropic-beta"}
            }
        )
        if self.upstream.slug == "anthropic":
            for name, value in (protocol_headers or {}).items():
                if (
                    name.lower() == "anthropic-beta"
                    and isinstance(value, str)
                    and len(value) <= 1024
                    and re.fullmatch(r"[A-Za-z0-9._-]+(?:,[A-Za-z0-9._-]+)*", value)
                ):
                    headers["anthropic-beta"] = value

        # Batches reject streaming, and BYOK batches bill the user's own
        # provider under terms this ledger cannot split per request.
        batched = (
            self._batch is not None
            and self.upstream == OPENROUTER
            and path == "/chat/completions"
            and not priced.body.get("stream")
            and self.policy.kind == "managed_model"
        )

        # OpenRouter serves the Decisions API under /api/alpha, not the /api/v1
        # base. Only the managed OpenRouter route admits "/decisions" above.
        base_url = "https://openrouter.ai/api/alpha" if path == "/decisions" else self.upstream.base_url

        def send() -> PaidResult[ModelHTTPResult]:
            """Send exactly once and retain trusted usage even for a provider error response."""
            chunks = []
            interrupted = False
            if batched:
                assert self._batch is not None
                answer = self._batch.run(priced.body, batch_rates(priced.quote))
                return settle(answer.status, "application/json", answer.body, answer.interrupted, None)
            with self._client.stream(
                "POST",
                f"{base_url}{path}",
                headers=headers,
                content=request_content(priced.body),
                follow_redirects=False,
            ) as response:
                content_type = response.headers.get("content-type", "application/json")
                try:
                    for chunk in response.iter_bytes():
                        chunks.append(chunk)  # noqa: PERF402 - Preserve received chunks if the iterator raises.
                except httpx.HTTPError:
                    interrupted = True
                content = b"".join(chunks)
                status = response.status_code
                retry_after = response.headers.get("retry-after")
            return settle(status, content_type, content, interrupted, retry_after)

        def settle(
            status: int, content_type: str, content: bytes, interrupted: bool, retry_after: str | None
        ) -> PaidResult[ModelHTTPResult]:
            """Turn a provider answer into its measured charge and the relay's response.

            Args:
                status: The provider's HTTP status.
                content_type: The provider's response content type.
                content: The response body as received.
                interrupted: Whether the body stream broke before its end.
                retry_after: The provider's ``Retry-After`` header, if any.

            Returns:
                The measured charge and the response to relay.
            """
            failure = None
            if path == "/responses":
                identity, usage, complete = responses_receipt(content, content_type)
                # A plain error body is never a response object, so it has no terminal status;
                # without this it would count as interrupted and could never be a refusal.
                bare_error = status >= 400 and identity is None and usage is None
                interrupted = interrupted or not (complete or bare_error)
                failure = responses_failure(content, content_type)
            else:
                interrupted = interrupted or not response_complete(
                    content, content_type, finish_reason_ends=self.policy.kind == "byok_model"
                )
                identity, usage = response_usage(content, content_type)
            evidence: dict[str, Any] = {
                "provider": self.upstream.slug,
                "model": self.model,
                "request_id": identity,
                "status": status,
                "usage": usage,
                "interrupted": interrupted,
            }
            # A batched answer's wait is mostly the batch window and polling, not the model.
            if batched:
                evidence["batched"] = True
            else:
                evidence["latency_ms"] = round((time.monotonic() - started) * 1000)
            if tags:
                evidence["tags"] = tags
            if failure is not None:
                evidence["failure"] = failure
            amount = None
            if (
                self.policy.kind != "byok_model"
                and not interrupted
                and usage is not None
                and usage.get("cost") is not None
            ):
                amount = usage_charge(usage)
            if self.policy.kind != "byok_model" and self.upstream == OPENROUTER and amount is None and identity:
                reconciled, reason, retry = (
                    self._lookup_generation(identity)
                    if GENERATION_ID.fullmatch(identity)
                    else (None, "nothing, because /generation does not accept this id", False)
                )
                for delay in GENERATION_LOOKUP_DELAYS:
                    if not retry:
                        break
                    time.sleep(delay)
                    reconciled, reason, retry = self._lookup_generation(identity)
                if reconciled is not None:
                    amount, record = reconciled
                    evidence["generation"] = record
                else:
                    receipt = (
                        "an interrupted answer"
                        if interrupted
                        else "an answer with no usage"
                        if usage is None
                        else "an answer with no cost"
                        if usage.get("cost") is None
                        else "an answer with an unusable cost"
                    )
                    logger.warning(
                        "No confirmed cost for a %s call (%s): the provider sent %s, and the generation lookup gave %s.",
                        self.model,
                        identity,
                        receipt,
                        reason,
                    )
            # An error answer that names no generation and reports no usage is the provider
            # refusing the request before anything billable existed (rate limits, moderation,
            # malformed bodies); holding its coverage would wait on a receipt never written.
            refused = status >= 400 and identity is None and usage is None and not interrupted
            result = ModelHTTPResult(status, content_type, content)
            if status == 404 and self._data_policy is not None and b"data policy" in content.lower():
                result = ModelHTTPResult(404, "application/json", data_policy_refusal(self.model, self._data_policy))
            if self.upstream == OPENROUTER and status == 402 and not interrupted:
                managed = self.policy.kind == "managed_model"
                body, hold = funds_refusal(managed, retry_after)
                self._refusal = (body, time.monotonic() + hold)
                result = ModelHTTPResult(402, "application/json", body)
                if managed and retry_after is None:
                    logger.error(
                        "OpenRouter refused a managed %s call with 402: the account or the key is out of "
                        "funds. Check the balance and Auto Top-Up.",
                        self.model,
                    )
                    notify_managed_refusal(self.model)
            if interrupted:
                result = ModelHTTPResult(
                    502,
                    "application/json",
                    json.dumps(
                        {
                            "error": {
                                "type": "provider_interrupted",
                                "message": "The provider response ended before completion.",
                            }
                        }
                    ).encode(),
                )
            if failure is not None and amount is None:
                logger.warning("The provider failed a %s response (%s): %s", self.model, identity, failure)
            return PaidResult(
                value=result,
                provider_usd=amount,
                evidence=evidence,
                provider_request_id=identity,
                refused=refused,
                failure=failure if amount is None and not refused else None,
            )

        return self.runtime.execute(
            priced.quote,
            self.policy,
            send,
            operation_key=physical_key,
            cost_kind="model",
            role=self.role,
            attempt=attempt,
            box=tags.get(BOX_KEY),
            for_box=tags.get(FOR_BOX_KEY),
            latch=latch,
            deadline=deadline,
        )

    def stop_batch(self) -> None:
        """Release callers waiting on an economy batch when the run closes."""
        if self._batch is not None:
            self._batch.stop()
        for candidate in self.fallbacks:
            candidate.stop_batch()

    def reconcile(self, generation_id: str) -> tuple[Decimal, dict[str, Any]] | None:
        """Read provider billing evidence without launching or repeating inference.

        Args:
            generation_id: Identity returned by the original paid request.

        Returns:
            Measured USD and usage-only evidence, or None while the bill is unavailable.

        Raises:
            GenerationNotFoundError: When the lookup answers HTTP 404.
        """
        reconciled, reason, _ = self._lookup_generation(generation_id)
        if reconciled is None:
            logger.info(
                "No confirmed cost for %s generation %s yet: the lookup gave %s.", self.model, generation_id, reason
            )
        if reason == "HTTP 404":
            raise GenerationNotFoundError(f"OpenRouter does not find generation {generation_id} (HTTP 404).")
        return reconciled

    def _lookup_generation(self, generation_id: str) -> tuple[tuple[Decimal, dict[str, Any]] | None, str, bool]:
        """Ask OpenRouter once for a generation's final bill, and say why it gave none.

        Args:
            generation_id: Identity returned by the original paid request.

        Returns:
            Measured USD and usage-only evidence, or None; a short reason that
            holds no secret or prompt text; and whether a later lookup can help.
        """
        if self.upstream != OPENROUTER:
            return None, "no lookup for this provider", False
        return lookup_generation(self._client, self._api_key, generation_id, self.model)


def lookup_generation(
    client: httpx.Client, api_key: str, generation_id: str, model: str
) -> tuple[tuple[Decimal, dict[str, Any]] | None, str, bool]:
    """Ask OpenRouter once for a generation's final bill, and say why it gave none.

    Args:
        client: HTTP client for the lookup.
        api_key: The OpenRouter key that paid for the generation.
        generation_id: Identity returned by the original paid request.
        model: The exact model slug that the generation must name.

    Returns:
        Measured USD and usage-only evidence, or None; a short reason that
        holds no secret or prompt text; and whether a later lookup can help.
    """
    try:
        response = client.get(
            "https://openrouter.ai/api/v1/generation",
            params={"id": generation_id},
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=GENERATION_LOOKUP_TIMEOUT_SECONDS,
        )
        status = response.status_code
        if not response.is_success:
            return None, f"HTTP {status}", status in {404, 408, 425, 429} or status >= 500
        record = response.json().get("data")
    except httpx.HTTPError as error:
        return None, f"a transport error ({type(error).__name__})", True
    except ValueError:
        return None, "a response that is not JSON", False
    if not isinstance(record, dict):
        return None, "no generation record", False
    if record.get("id") != generation_id:
        return None, "an id mismatch", False
    if record.get("model") != model:
        return None, f"a model mismatch ({str(record.get('model'))[:128]!r})", False
    if record.get("total_cost") is None:
        return None, "no total_cost", True
    safe = {
        key: record[key]
        for key in (
            "id",
            "model",
            "provider_name",
            "total_cost",
            "upstream_inference_cost",
            "native_tokens_prompt",
            "native_tokens_completion",
            "native_tokens_reasoning",
            "num_search_results",
            "is_byok",
        )
        if key in record
    }
    try:
        amount = generation_charge(record)
    except UnpricedOperationError:
        return None, "an invalid total_cost", False
    if amount is None:
        return None, "an ambiguous billing scope", False
    return (amount, safe), "a confirmed cost", False


OpenRouterDispatcher = ProviderDispatcher
