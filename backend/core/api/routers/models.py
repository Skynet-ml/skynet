"""Routes for the model catalog and live discovery. [INTERNAL]

``GET /models`` returns the curated catalog. ``POST /models/discover`` probes
an OpenAI-compatible endpoint for its available models. ``POST
/models/call-holds`` prices the reservation one call of each model takes.

All endpoints are hidden from the public Scalar reference (none are in
``_SCALAR_PUBLIC_PATHS``) — devs hitting ``/run`` directly pass model
strings explicitly and don't need the catalog/discovery dance.
"""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json as _json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import fields
from decimal import Decimal
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from ...billing.byok_upstreams import bearer_headers
from ...billing.mcp_broker import is_metadata_address, is_public_address
from ...billing.openrouter_quotes import fetch_endpoint_prices, price_text_request, resolve_model_slug
from ...billing.operation_pricing import ChargePolicy, UnpricedOperationError
from ...billing.vercel_usage import sandbox_hold_cents
from ...config import settings
from ...local.chat_providers import acp_registry
from ...local.t3.accounts import engine_account
from ...local.t3.client import T3EngineError
from ...local.t3.engine import get_engine
from ...service_gateway.optimization.blackbox.runner import DEFAULT_MAX_TOKENS
from ...service_gateway.optimization.blackbox.sandbox_contract import SandboxSpec
from ...service_gateway.optimization.blackbox.sandbox_runtime import COVERAGE_SLICE_SECONDS
from ..artificial_analysis import with_artificial_analysis_links
from ..auth import AuthenticatedUser, get_authenticated_user
from ..interview_model import with_interview_default
from ..lab_logos import LOGO_TTL_SECONDS, LabLogoCache, lab_slug
from ..model_catalog import (
    CatalogModel,
    ModelCatalogResponse,
    get_byok_catalog_cached,
    get_catalog_cached,
    with_zero_retention,
)
from ..model_fast_mode import fast_providers, tier_price_ranges, ultrafast_providers
from ..response_limits import AGENT_MAX_LIST, AGENT_MAX_TEXT, cap_list, truncate_text

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

_DISCOVER_ALLOWED_SCHEMES = frozenset({"http", "https"})


def _validate_discover_url(raw_url: str) -> tuple[str, str | None, str | None]:
    """Validate ``raw_url`` for use as a /models/discover probe target.

    Resolves the hostname exactly once and validates every resolved address,
    returning the first validated IP so the caller can pin the connection to
    it — closing the DNS-rebinding TOCTOU where a second lookup at connect time
    could swap in a private/metadata address.

    Args:
        raw_url: The user-supplied base URL to validate.

    Returns:
        A ``(normalised_url, pinned_ip, error)`` tuple. ``error`` is ``None``
        when the URL passed every check and ``pinned_ip`` is the validated
        address to connect to; on failure ``pinned_ip`` is ``None`` and
        ``error`` is a short reason string that never echoes the URL itself.
    """
    parsed = urlparse(raw_url)
    if parsed.scheme.lower() not in _DISCOVER_ALLOWED_SCHEMES:
        return raw_url, None, "Only http/https schemes are allowed"
    host = parsed.hostname
    if not host:
        return raw_url, None, "URL is missing a hostname"
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return raw_url, None, "Hostname could not be resolved"
    addresses = {ipaddress.ip_address(info[4][0]) for info in infos}
    for addr in addresses:
        # Never probed, even with private-range discovery on: these are the
        # canonical credential-exfil paths in EC2/GCE/Azure/IBM.
        if is_metadata_address(addr):
            return raw_url, None, "Address is on the blocked metadata-service list"
    # In the desktop app the private network is the user's own, for example a model server at home.
    if not (settings.discover_allow_private or settings.local_mode):
        for addr in addresses:
            if not addr.is_loopback and not is_public_address(addr):
                return raw_url, None, "Refusing to probe link-local/private/reserved address"
    return raw_url, infos[0][4][0], None


def _open_pinned(url: str, headers: dict[str, str], pinned_ip: str, timeout: float) -> Any:
    """GET ``url`` while connecting only to ``pinned_ip``.

    Pins the TCP target to the address already cleared by
    :func:`_validate_discover_url`, closing the DNS-rebinding TOCTOU where a
    second lookup at connect time could swap in a private/metadata IP. The
    hostname still drives the ``Host`` header, SNI, and TLS certificate
    verification, and urllib's default error processing is preserved so a
    non-2xx response still raises :class:`urllib.error.HTTPError`. A redirect
    raises it too: urllib would send the key on with the redirected request.

    Args:
        url: Absolute http/https URL to GET.
        headers: Request headers (Accept, optional Authorization).
        pinned_ip: The validated IP literal to connect to.
        timeout: Per-connection timeout in seconds.

    Returns:
        The open ``http.client.HTTPResponse`` (usable as a context manager).
    """

    class _PinnedHTTPConnection(http.client.HTTPConnection):
        """HTTPConnection that dials the pinned IP instead of re-resolving."""

        def connect(self) -> None:
            """Open the socket to ``pinned_ip``, keeping the parsed host/port."""
            self.sock = socket.create_connection((pinned_ip, self.port), self.timeout)

    class _PinnedHTTPSConnection(http.client.HTTPSConnection):
        """HTTPSConnection that dials the pinned IP; SNI/cert use the hostname."""

        def connect(self) -> None:
            """Open a TLS socket to ``pinned_ip`` verified against the hostname."""
            sock = socket.create_connection((pinned_ip, self.port), self.timeout)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)

    class _PinnedHTTPHandler(urllib.request.HTTPHandler):
        """urllib handler routing http:// through the pinned connection."""

        def http_open(self, req: urllib.request.Request) -> Any:
            """Open ``req`` via the pinned HTTP connection."""
            return self.do_open(_PinnedHTTPConnection, req)

    class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
        """urllib handler routing https:// through the pinned connection."""

        def https_open(self, req: urllib.request.Request) -> Any:
            """Open ``req`` via the pinned HTTPS connection."""
            return self.do_open(_PinnedHTTPSConnection, req)

    class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        """urllib handler that follows no redirect."""

        def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
            """Refuse the redirect, so urllib raises its HTTP status as an error.

            Args:
                req: The redirected request.
                fp: The response body.
                code: The HTTP status.
                msg: The HTTP reason.
                headers: The response headers.
                newurl: The address that the server names.
            """

    opener = urllib.request.build_opener(_PinnedHTTPHandler, _PinnedHTTPSHandler, _NoRedirectHandler)
    request = urllib.request.Request(url, headers=headers, method="GET")
    return opener.open(request, timeout=timeout)


class DiscoverModelsRequest(BaseModel):
    """Request payload for POST /models/discover."""

    base_url: str
    api_key: str | None = None


class DiscoverModelsResponse(BaseModel):
    """Response payload for POST /models/discover."""

    models: list[str] = []
    base_url: str
    error: str | None = None
    truncated: bool = False
    total: int | None = None
    reasoning_models: list[str] = []


# OpenRouter-style listings name the request parameters each model takes. The
# effort slider sends a top-level ``reasoning_effort``, which LiteLLM's
# ``openai/`` route passes through unchanged. A listing that names only the
# ``reasoning`` object may refuse that field, so only this name counts.
_REASONING_PARAMETERS = frozenset({"reasoning_effort"})


def discover_models_at_endpoint(
    base_url: str,
    api_key: str | None = None,
    *,
    limit: int | None = AGENT_MAX_LIST,
) -> DiscoverModelsResponse:
    """Fetch model ids from one validated OpenAI-compatible endpoint.

    Args:
        base_url: Provider API base URL.
        api_key: Optional bearer secret.
        limit: Cap on returned ids (the agent-tool default); ``None`` returns
            every id so a user-facing catalog is not silently clipped.

    Returns:
        Discovered model ids, or a bounded error response. ``reasoning_models``
        holds the ids whose listing declares ``reasoning_effort``.
    """
    base = base_url.rstrip("/")
    _, pinned_ip, validation_error = _validate_discover_url(base)
    if validation_error is not None or pinned_ip is None:
        return DiscoverModelsResponse(
            models=[],
            base_url=base,
            error=truncate_text(validation_error or "Hostname could not be resolved", AGENT_MAX_TEXT),
        )
    # The HTTP client's own error for such a key repeats the key text.
    if api_key and not (api_key.isascii() and api_key.isprintable()):
        return DiscoverModelsResponse(
            models=[], base_url=base, error="The API key has characters that an HTTP header cannot carry"
        )
    candidates = [f"{base}/v1/models", f"{base}/models"]
    headers = {"Accept": "application/json"}
    if api_key:
        headers.update(bearer_headers(api_key))

    last_error: str | None = None
    for url in candidates:
        try:
            with _open_pinned(url, headers, pinned_ip, timeout=8) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            data = _json.loads(body)
            raw = data.get("data") if isinstance(data, dict) else data
            if not isinstance(raw, list):
                last_error = "Unexpected response shape"
                continue
            ids: list[str] = []
            reasoning: set[str] = set()
            for item in raw:
                if isinstance(item, dict):
                    val = item.get("id") or item.get("name")
                    if isinstance(val, str) and val:
                        ids.append(val)
                        params = item.get("supported_parameters")
                        if isinstance(params, list) and _REASONING_PARAMETERS.intersection(
                            p for p in params if isinstance(p, str)
                        ):
                            reasoning.add(val)
                elif isinstance(item, str):
                    ids.append(item)
            sorted_ids = sorted(set(ids))
            clipped, truncated, total = cap_list(sorted_ids, limit if limit is not None else len(sorted_ids))
            return DiscoverModelsResponse(
                models=clipped,
                base_url=base,
                truncated=truncated,
                total=total,
                reasoning_models=sorted(reasoning.intersection(clipped)),
            )
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}"
            if exc.code == 404:
                continue
            break
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = str(exc.reason if hasattr(exc, "reason") else exc)
            break
        except (ValueError, _json.JSONDecodeError) as exc:
            last_error = f"Invalid JSON: {exc}"
            break
    return DiscoverModelsResponse(
        models=[],
        base_url=base,
        error=truncate_text(last_error or "Unable to fetch models", AGENT_MAX_TEXT),
    )


class AgentModelEntry(BaseModel):
    """Agent-safe model row: single canonical name, no display label.

    The shared catalog model carries both ``value`` (provider-prefixed,
    submit-ready) and ``label`` (display-only, no prefix). Exposing both to
    the agent tempted it to copy ``label``, producing un-prefixed
    ``model_name`` like ``gpt-4o-mini`` that dspy.LM rejects. This shape
    drops ``label`` entirely so the agent has exactly one identifier to
    pass to ``update_wizard_state`` / ``submit_job``.
    """

    name: str = Field(
        description=(
            "Pass this verbatim as ``model_name`` to update_wizard_state and "
            "submit endpoints. Always provider-prefixed (e.g. ``openai/gpt-4o-mini``)."
        ),
    )
    provider: str = Field(description="Provider slug (e.g. ``openai``, ``anthropic``).")
    supports_thinking: bool = Field(default=False)
    supports_vision: bool = Field(default=False)
    max_input_tokens: int | None = Field(default=None)
    recommended_for: list[Literal["model_config", "reflection_model_config"]] = Field(
        default_factory=list,
        description=(
            "The wizard fields this model is the recommended default for: "
            "``model_config`` (task model) and ``reflection_model_config``. "
            "Pick these unless the user or the task asks for another model."
        ),
    )


class AgentModelCatalogResponse(BaseModel):
    """Envelope for ``GET /models/for-agent`` — only canonical, submit-ready names."""

    models: list[AgentModelEntry]


def _catalog_agent_entries(models: list[CatalogModel]) -> list[AgentModelEntry]:
    """Project catalog rows to the agent-safe shape (drops label) and mark the wizard defaults.

    The marks follow ``defaultModels`` in ``frontend/src/features/submit/lib/wizard-v2.ts``:
    the ``is_default`` model for the task model, the ``is_strongest`` model (else the
    ``is_default`` one) for reflection. Keep the two in sync.

    Args:
        models: The rows of the shared model catalog.

    Returns:
        One ``AgentModelEntry`` per row, exposing only the canonical prefixed name.
    """
    default = next((m.value for m in models if m.is_default), None)
    strongest = next((m.value for m in models if m.is_strongest), None) or default
    return [
        AgentModelEntry(
            name=model.value,
            provider=model.provider,
            supports_thinking=model.supports_thinking,
            supports_vision=model.supports_vision,
            max_input_tokens=model.max_input_tokens,
            recommended_for=[
                field
                for field, pick in (("model_config", default), ("reflection_model_config", strongest))
                if pick == model.value
            ],
        )
        for model in models
    ]


class CallHoldModel(BaseModel):
    """One model role whose single-call reservation the wizard needs."""

    name: str = Field(min_length=1, max_length=200)
    token_source: Literal["managed", "byok"] = "managed"


class CallHoldsRequest(BaseModel):
    """Request payload for POST /models/call-holds."""

    models: list[CallHoldModel] = Field(max_length=16)


class CallHold(BaseModel):
    """The charged cents one call of a model reserves before it is sent."""

    name: str
    token_source: Literal["managed", "byok"]
    cents: float | None = Field(
        default=None,
        description="Charged cents one call reserves; null when the model has no verified pricing.",
    )


class CallHoldsResponse(BaseModel):
    """Response payload for POST /models/call-holds."""

    holds: list[CallHold]
    box_hold_cents: float = Field(
        description="Charged cents the sandboxes a setup check or run opens hold before its first model call.",
    )


# A setup check, like a run's first step, opens an outer box and then a
# workspace box inside it before any model call, and each funds its first
# coverage slice up front; those holds stay until the boxes close.
_BOXES_BEFORE_FIRST_CALL = 2


def box_hold_cents() -> Decimal:
    """Price what a check's or run's boxes hold before its first model call.

    Returns:
        Charged cents for two deny-all boxes of the default size, each funded
        for its first coverage slice.
    """
    vcpus = next(field.default for field in fields(SandboxSpec) if field.name == "vcpus")
    return _BOXES_BEFORE_FIRST_CALL * sandbox_hold_cents(lifetime_ms=COVERAGE_SLICE_SECONDS * 1000, vcpus=vcpus)


# Endpoint prices move rarely, and the wizard re-asks on every model change.
_CALL_HOLD_TTL_SECONDS = 300.0


def call_hold_cents(name: str, token_source: str, *, client: httpx.Client) -> Decimal | None:
    """Price one model call the way the gateway reserves it before dispatch.

    The gateway bounds a call's input by the endpoint's whole context window
    and its output by the sandbox ``llm()`` cap, so a single call can need far
    more than a run's expected usage. Pricing a stand-in body through the same
    ``price_text_request`` keeps the wizard's limit floor equal to that hold.

    Args:
        name: The model as the wizard names it, optionally ``openrouter/``-prefixed.
        token_source: ``managed`` for platform-paid calls, ``byok`` for the caller's key.
        client: HTTP client for the public OpenRouter catalog.

    Returns:
        The hold in charged cents, or ``None`` when the model has no verified pricing.
    """
    if token_source == "byok":
        return Decimal(0)
    try:
        slug = resolve_model_slug(name, client=client)
        catalog = fetch_endpoint_prices(slug, client=client)
        body = {"model": slug, "messages": [{"role": "user", "content": ""}], "max_tokens": DEFAULT_MAX_TOKENS}
        policy = ChargePolicy("byok_model" if token_source == "byok" else "managed_model")
        return price_text_request(body, catalog, policy).quote.maximum.total
    except (UnpricedOperationError, httpx.HTTPError, ValueError):
        return None


async def _engine_icon(provider_id: str) -> str | None:
    """Ask the chat engine for the icon of an agent that the user added.

    Args:
        provider_id: Skynet's provider id, for example ``acp:goose``.

    Returns:
        The address of the icon, or None when the engine is off or does not have the agent.
    """
    try:
        rows = await get_engine().client().call("providers", "list")
    except T3EngineError:
        return None
    account = engine_account(provider_id)
    return next((row.get("icon") for row in rows if row["account"] == account), None)


def _registry_icon(agent_id: str) -> str | None:
    """Return the icon that the registry index of this Mac names. Elsewhere there is no index.

    Args:
        agent_id: The registry agent id, for example ``goose``.

    Returns:
        The address of the icon, or None.
    """
    registry = acp_registry.default_catalog()
    agent = registry.agent(agent_id) if registry else None
    return agent.get("icon") if agent else None


def create_models_router(
    *,
    http_client: Callable[[], httpx.Client] | None = None,
    logo_cache: LabLogoCache | None = None,
) -> APIRouter:
    """Build the models router.

    Args:
        http_client: Factory for the client that reads OpenRouter prices; tests
            pass one over a mock transport.
        logo_cache: The lab logo cache; tests pass one over a mock transport.

    Returns:
        A FastAPI ``APIRouter`` exposing ``/models``, ``/models/for-agent``,
        ``/models/discover`` and ``/models/call-holds``.
    """
    router = APIRouter()
    make_client = http_client or (lambda: httpx.Client(timeout=10, follow_redirects=False, trust_env=False))
    hold_cache: dict[tuple[str, str], tuple[float, Decimal | None]] = {}
    hold_lock = threading.Lock()
    logos = logo_cache or LabLogoCache()

    @router.get(
        "/models",
        response_model=ModelCatalogResponse,
        summary="List the curated model catalog",
    )
    def list_models() -> ModelCatalogResponse:
        """List available models for the frontend (value + label + grouping).

        Frontend-only: the agent must hit ``/models/for-agent`` instead, which
        returns a single canonical ``name`` per row so the agent cannot pick
        the display-only label and ship an un-prefixed ``model_name``.

        Response is effectively static per process lifetime (cached 5 min).

        Returns:
            The cached catalog including each model's availability flag.
        """
        return with_artificial_analysis_links(with_interview_default(with_zero_retention(get_catalog_cached())))

    @router.get("/models/logos/{slug}", summary="Get a model lab's current icon", include_in_schema=False)
    async def lab_logo(slug: str) -> Response:
        """Serve a lab's icon from the LobeHub icon set, one file for both themes.

        Args:
            slug: The frontend provider slug, for example ``stepfun``, or ``acp:<id>``
                for an ACP registry agent.

        Returns:
            The SVG icon, cached by the browser for a day.

        Raises:
            HTTPException: 404 for a slug the catalog does not know, or when no icon loads, so
                the frontend shows its bundled mark.
        """
        # The route needs no sign-in, so it fetches only for labs the catalog
        # knows. Any other slug would cost a CDN call and a cache entry.
        if slug.startswith(acp_registry.PROVIDER_ID_PREFIX):
            agent_id = slug.removeprefix(acp_registry.PROVIDER_ID_PREFIX)
            icon = await _engine_icon(slug) or await asyncio.to_thread(_registry_icon, agent_id)
            logo = await asyncio.to_thread(logos.agent_icon, agent_id, icon)
        else:
            catalog = await asyncio.to_thread(get_catalog_cached)
            known = {lab_slug(m.value) for m in catalog.models} | {p.slug for p in catalog.providers}
            logo = await asyncio.to_thread(logos.get, slug) if slug in known else None
        if logo is None:
            raise HTTPException(status_code=404, detail="No logo for this provider")
        return Response(
            content=logo.svg(),
            media_type="image/svg+xml",
            headers={
                "Cache-Control": f"public, max-age={LOGO_TTL_SECONDS}",
                "X-Content-Type-Options": "nosniff",
                # The icon is third-party SVG; this keeps a direct open of it inert.
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
                # The page reads the icon with a CORS fetch. Without this, a copy
                # cached by a plain request (no CORS headers) would answer that
                # fetch for a day, and the fetch would fail.
                "Vary": "Origin",
            },
        )

    @router.get("/models/fast-mode", summary="Check priority endpoint availability")
    def model_fast_mode(model: str, current_user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report whether the selected OpenRouter model offers priority or Ultrafast routing.

        Only catalog models reach OpenRouter, so a caller cannot make the
        server fetch metadata for arbitrary ids.

        Args:
            model: The frontend's fully qualified model id.
            current_user: The signed-in caller.

        Returns:
            Whether public endpoint metadata lists an available priority tier
            and an available Ultrafast tier, and each tier's price range as
            multiples of the standard price.
        """
        known = any(entry.value == model for entry in get_catalog_cached().models) or any(
            entry.value == model for entry in get_byok_catalog_cached().models
        )
        prices = tier_price_ranges(model) if known else {"fast": None, "ultrafast": None}
        return {
            "supports_fast": known and bool(fast_providers(model)),
            "supports_ultrafast": known and bool(ultrafast_providers(model)),
            "fast_price_range": prices["fast"],
            "ultrafast_price_range": prices["ultrafast"],
        }

    @router.get(
        "/models/byok",
        response_model=ModelCatalogResponse,
        summary="List BYOK-eligible models (the caller authenticates each run with their own key)",
    )
    def list_byok_models() -> ModelCatalogResponse:
        """List every BYOK-offered provider's chat models, regardless of platform keys.

        In bring-your-own-key mode a run authenticates with the user's own
        provider key, so availability isn't gated on a platform key the way
        ``/models`` is. The client narrows this to the providers it has saved
        keys for. Unauthenticated and effectively static, like ``/models`` — the
        payload is just public registry data.

        Returns:
            The BYOK model catalog (all offered providers' chat models).
        """
        return get_byok_catalog_cached()

    @router.get(
        "/models/for-agent",
        response_model=AgentModelCatalogResponse,
        operation_id="list_models_for_agent",
        summary="List submit-ready model names (provider-prefixed) for the generalist agent",
        tags=["agent"],
    )
    def list_models_for_agent(
        current_user: AuthenticatedUserDep, query: str | None = None
    ) -> AgentModelCatalogResponse:
        """List models; copy each entry's ``name`` verbatim into ``model_name`` when submitting. Pass ``query`` to filter by name substring (case-insensitive, e.g. ``query="gpt-5.4"``) — the unfiltered catalog is ~18KB across 130 models, so always pass ``query`` when the user named a model. A filtered list still includes the recommended models (``recommended_for`` not empty).

        Args:
            current_user: The authenticated caller (required).
            query: Optional case-insensitive substring to filter model names.
                Common patterns: a provider slug (``"openai"``), a family
                (``"gpt-5"``), or an exact-ish model name
                (``"gpt-5.4-nano"``). Omit to fetch the full catalog.
                The recommended models stay in the list whatever the query.

        Returns:
            The (optionally filtered) catalog, plus the recommended rows, projected to
            ``{name, provider, …}`` rows.
        """
        entries = _catalog_agent_entries(get_catalog_cached().models)
        if query:
            needle = query.lower()
            # The agent always passes a query (SKY-791), so the recommended
            # rows stay in or the agent never sees the wizard defaults.
            entries = [entry for entry in entries if needle in entry.name.lower() or entry.recommended_for]
        return AgentModelCatalogResponse(models=entries)

    @router.post(
        "/models/discover",
        response_model=DiscoverModelsResponse,
        summary="Probe an OpenAI-compatible endpoint for its model list",
        tags=["agent"],
    )
    def discover_models(payload: DiscoverModelsRequest, current_user: AuthenticatedUserDep) -> DiscoverModelsResponse:
        """Probe an OpenAI-compatible endpoint for its model list.

        Tries ``{base_url}/v1/models`` then ``{base_url}/models``. Never
        raises: on any failure ``models`` is empty and ``error`` describes
        the reason.

        Args:
            payload: The endpoint URL plus optional bearer token.
            current_user: The authenticated caller (required; the probe is an
                outbound request on the operator's network).

        Returns:
            Discovered model ids (clipped) with truncation flag, or an
            error message when the endpoint is unreachable.
        """
        return discover_models_at_endpoint(payload.base_url, payload.api_key)

    @router.post(
        "/models/call-holds",
        response_model=CallHoldsResponse,
        summary="Price the reservation one call of each model takes",
    )
    def model_call_holds(payload: CallHoldsRequest, current_user: AuthenticatedUserDep) -> CallHoldsResponse:
        """Return the charged cents one call of each model reserves before it is sent.

        A spending limit under this hold plus the boxes' holds refuses the run
        at its first model call, so the wizard holds Continue until the limit
        covers both.

        Args:
            payload: The run's model roles and their token sources.
            current_user: The authenticated caller (required; each price is an
                outbound catalog read).

        Returns:
            One hold per requested model, ``cents`` null when it is unpriced.
        """
        now = time.monotonic()
        holds: list[CallHold] = []
        with make_client() as client:
            for model in payload.models:
                key = (model.name, model.token_source)
                with hold_lock:
                    cached = hold_cache.get(key)
                if cached is None or now - cached[0] > _CALL_HOLD_TTL_SECONDS:
                    cached = (now, call_hold_cents(model.name, model.token_source, client=client))
                    with hold_lock:
                        hold_cache[key] = cached
                cents = cached[1]
                holds.append(
                    CallHold(
                        name=model.name,
                        token_source=model.token_source,
                        cents=None if cents is None else float(cents),
                    )
                )
        return CallHoldsResponse(holds=holds, box_hold_cents=float(box_hold_cents()))

    return router
