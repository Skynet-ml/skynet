"""Prepaid-balance billing routes: wallet, usage, Stripe records, and checkout.

Backs the in-app wallet and the add-funds/paywall page — a pay-as-you-go
prepaid balance is the only plan.
Authenticated routes resolve the caller via the shared session-JWT/PAT
dependency and key every operation on ``user.username`` (the lowercased email).
The webhook route is deliberately unauthenticated — Stripe can't present a
bearer token — and instead verifies the event's signature in the service.

Ledger reads succeed even when Stripe is unconfigured (zero balance);
Stripe-backed reads report unavailability, and mutations raise
``DomainError("billing.not_configured", 503)``.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Annotated, Any, Literal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import AliasChoices, BaseModel, Field

from ...billing import ProviderKeyVault, StripeBillingService, openrouter_oauth
from ...billing.byok_vault import ProviderKeyView, ResolvedConnection
from ...billing.pricing import BYOK_FEE_FRACTION, sandbox_markup, usage_markup
from ...billing.service import (
    CUSTOM_CENTS_MAX,
    CUSTOM_CENTS_MIN,
    PURCHASE_FEE_FIXED_CENTS,
    PURCHASE_FEE_RATE,
    BillingProfileSnapshot,
)
from ...brand import APP_NAME
from ...config import settings
from ...local import byok_sync, hosted_link
from ...provider_registry import BYOK_TO_LITELLM_PROVIDER
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_catalog import (
    CatalogModel,
    CatalogProvider,
    ModelCatalogResponse,
    get_byok_catalog_cached,
    narrow_models_to_served,
    probe_byok_provider_models,
)
from ..model_router import custom_endpoint_model_value, keyed_custom_pick, serves_custom_endpoint
from .models import discover_models_at_endpoint

logger = logging.getLogger(__name__)

_GENERIC_EFFORTS = ("low", "medium", "high")

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# Default usage window when the dashboard omits an explicit range.
USAGE_DEFAULT_WINDOW_DAYS = 30

# The agent's wallet tool sends only the newest ledger rows: the full list
# fills the agent's context, and the chat card shows a short list (SKY-798).
AGENT_WALLET_USAGE_ROWS = 3

# A key read in the Mac app pulls the linked account's keys at most this
# often, so a page that loads keys and models does not call hosted each time.
BYOK_PULL_INTERVAL_SECONDS = 30.0


def _parse_instant(value: str | None, default: datetime) -> datetime:
    """Parse an ISO-8601 query value into a UTC-aware instant, or fall back.

    Tolerates a trailing ``Z`` and a naive value (assumed UTC). A malformed or
    missing value yields ``default`` rather than a 422, so a stray query string
    degrades to the default window instead of failing the dashboard read.

    Args:
        value: Raw query-string value, or ``None`` when the param was omitted.
        default: Instant returned when ``value`` is missing or unparseable.

    Returns:
        A timezone-aware UTC datetime.
    """
    if not value:
        return default
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return default
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _usage_zone(name: str | None) -> ZoneInfo | Any:
    """Resolve the Usage tab's IANA time zone, falling back to UTC.

    Like :func:`_parse_instant`, a bad value degrades to the default instead of a 422.

    Args:
        name: The zone name from the query string, or ``None``.

    Returns:
        The zone, or UTC.
    """
    try:
        return ZoneInfo(name) if name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


# Live ``/models`` listings are refetched per account at most this often; a key
# save/verify/remove clears the entry immediately so the picker never lags a
# mutation. The signature guards against a stale hit after an out-of-band change.
_BYOK_USER_CATALOG_TTL_SECONDS = 300
_byok_user_catalog_cache: dict[str, tuple[tuple, float, ModelCatalogResponse]] = {}
# The same for the list with the models of custom endpoints, which only a chat asks for.
_byok_chat_catalog_cache: dict[str, tuple[tuple, float, ModelCatalogResponse]] = {}
_byok_user_catalog_lock = Lock()


def _invalidate_byok_user_catalog(username: str | None = None) -> None:
    """Drop the cached per-account BYOK catalog for one account, or all.

    Args:
        username: Account whose entry is dropped; ``None`` clears every entry.
    """
    with _byok_user_catalog_lock:
        for cache in (_byok_user_catalog_cache, _byok_chat_catalog_cache):
            if username is None:
                cache.clear()
            else:
                cache.pop(username, None)


def _live_model_index(view: ProviderKeyView, resolved: ResolvedConnection | None) -> dict[str, dict] | None:
    """Fetch the models one verified connection can actually reach.

    A custom endpoint is discovered through the SSRF-validated path (uncapped,
    since this feeds a user-facing picker rather than an agent tool); a native
    provider key is probed at the provider's own ``/models`` URL.

    Args:
        view: The verified connection's masked view.
        resolved: Its decrypted secret and endpoint, or ``None`` when the vault
            could not decrypt it.

    Returns:
        The reachable model index keyed by ID, or ``None`` when nothing could
        be listed and the caller should fall back to the static registry.
    """
    if resolved is None:
        return None
    if view.api_base:
        discovered = discover_models_at_endpoint(view.api_base, resolved.secret, limit=None)
        if discovered.error:
            logger.warning("BYOK model discovery for %s failed: %s", view.provider, discovered.error)
            return None
        reasoning = set(discovered.reasoning_models)
        return {model_id: {"supports_reasoning": model_id in reasoning} for model_id in discovered.models}
    prefix = BYOK_TO_LITELLM_PROVIDER.get(view.provider, view.provider)
    return probe_byok_provider_models(prefix, resolved.secret)


def _custom_endpoint_models(view: ProviderKeyView, listing: dict[str, dict]) -> list[CatalogModel]:
    """Shape discovered custom-endpoint ids as catalog entries.

    Args:
        view: The custom connection the ids were discovered through.
        listing: Raw ids the endpoint listed, each with its declared flags.

    Returns:
        One ``openai/``- or ``openrouter/``-prefixed entry per non-empty id.
    """
    models: list[CatalogModel] = []
    seen: set[str] = set()
    for model_id, meta in listing.items():
        value = custom_endpoint_model_value(view.provider, model_id)
        if value is None or value in seen:
            continue
        seen.add(value)
        models.append(
            CatalogModel(
                value=value,
                label=model_id.strip().strip("/"),
                provider=view.provider,
                byok_provider=view.provider,
                available=True,
                supports_thinking=bool(meta.get("supports_reasoning")),
                reasoning_efforts=[],
            )
        )
    return models


def _custom_endpoint_reasoning(models: list[CatalogModel]) -> list[CatalogModel]:
    """Give a custom-endpoint model an effort ladder only when its endpoint declares thinking.

    Like T3 Code, the slider needs a declaration, never a guess from the
    model's name. The generic ladder must be explicit: every custom-endpoint
    id contains ``openai/``, so the client would otherwise guess OpenAI's.

    Args:
        models: The custom endpoint's catalog rows; ``supports_thinking`` is
            what the endpoint listing declared.

    Returns:
        The rows with their thinking controls.
    """
    return [
        m.model_copy(update={"reasoning_efforts": list(_GENERIC_EFFORTS) if m.supports_thinking else []})
        for m in models
    ]


def byok_catalog_for_user(
    vault: ProviderKeyVault, username: str, *, endpoint_models: bool = False
) -> ModelCatalogResponse:
    """List only the models the account's verified BYOK keys can actually run.

    Each verified connection contributes exactly the models routable through
    it: a custom endpoint's own listing, or the static registry entries for
    that provider narrowed to what its native ``/models`` endpoint reports for
    the user's key. Providers without a verified key contribute nothing, so an
    OpenRouter-served model can never appear under a direct-provider key (or
    vice versa). When a provider exposes no listing (Anthropic, Gemini, Cohere)
    or the probe fails, the static registry list stands in. In the Mac app, a
    custom endpoint's models run on the saved key. There, a custom endpoint
    that gives no listing adds no models, and the next read asks it again.

    Args:
        vault: Encrypted provider-connection vault.
        username: Account whose verified connections are surfaced.
        endpoint_models: Also list the models of custom endpoints on the hosted
            server, as the Mac app does. A hosted chat runs them; a hosted run cannot.

    Returns:
        Account-scoped catalog; empty when the account has no verified key.
    """
    # One key per provider: the key the run path uses, so the catalog shows the
    # models that key can run and never repeats a provider (SKY-958).
    verified = vault.run_keys(username, verified_only=True)
    signature = tuple((view.id, view.provider, view.api_base, view.added_at) for view in verified)
    now = time.monotonic()
    cache = _byok_chat_catalog_cache if endpoint_models else _byok_user_catalog_cache
    endpoint_models = endpoint_models or settings.local_mode
    with _byok_user_catalog_lock:
        hit = cache.get(username)
        if hit is not None and hit[0] == signature and now - hit[1] < _BYOK_USER_CATALOG_TTL_SECONDS:
            return hit[2]
    if not verified:
        return ModelCatalogResponse(providers=[], models=[])

    base = get_byok_catalog_cached()
    static_by_prefix: dict[str, list[CatalogModel]] = {}
    for model in base.models:
        static_by_prefix.setdefault(model.provider, []).append(model)
    static_providers = {provider.slug: provider for provider in base.providers}

    # Decrypt on the request thread — the vault's SQL session is not shared
    # across threads — and only fan the network listings out to the pool.
    jobs: list[tuple[ProviderKeyView, ResolvedConnection | None]] = []
    for view in verified:
        try:
            jobs.append((view, vault.resolve_connection(username, view.provider)))
        except DomainError as exc:
            logger.warning("BYOK connection %s is unusable for %s: %s", view.provider, username, exc.detail)
            jobs.append((view, None))
    with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
        listings = list(pool.map(lambda job: _live_model_index(*job), jobs))

    providers: list[CatalogProvider] = []
    models: list[CatalogModel] = []
    custom_providers: list[CatalogProvider] = []
    custom_models: list[CatalogModel] = []
    listing_missing = False
    for (view, _resolved), listing in zip(jobs, listings, strict=True):
        prefix = BYOK_TO_LITELLM_PROVIDER.get(view.provider, view.provider)
        static = static_by_prefix.get(prefix, [])
        if endpoint_models and view.api_base and listing is None:
            # The caller would offer the registry's models as the endpoint's own.
            listing_missing = True
            continue
        if view.api_base and listing is not None:
            # Only a chat runs an endpoint's own models; no hosted run
            # path can use them, so they stay out of the run picker.
            if not (endpoint_models and serves_custom_endpoint(view)):
                continue
            provider_models = _custom_endpoint_models(view, listing)
            custom_models.extend(provider_models)
        elif listing is not None:
            provider_models = narrow_models_to_served(prefix, static, listing, byok_provider=view.provider)
        else:
            provider_models = [model.model_copy(update={"byok_provider": view.provider}) for model in static]
        if not provider_models:
            continue
        if view.api_base:
            static_label = static_providers[prefix].label if prefix in static_providers else view.provider
            providers.append(
                CatalogProvider(
                    slug=view.provider,
                    label=view.label or static_label,
                    default_base_url=view.api_base,
                    has_env_key=True,
                )
            )
            if listing is not None:
                custom_providers.append(providers[-1])
        elif prefix in static_providers:
            providers.append(static_providers[prefix].model_copy(update={"has_env_key": True}))
        else:
            providers.append(CatalogProvider(slug=prefix, label=view.label or view.provider, has_env_key=True))
        models.extend(provider_models)

    response = ModelCatalogResponse(providers=providers, models=models)
    if endpoint_models and custom_models:
        # A chat runs a custom endpoint's models on its saved key.
        # Each row's id names its key, so two keys that list one model give two
        # rows, and each row runs on its own key.
        own_rows = {(model.byok_provider, model.value) for model in custom_models}
        slugs = {provider.slug for provider in response.providers}
        response = response.model_copy(
            update={
                "models": [
                    *(m for m in response.models if (m.byok_provider, m.value) not in own_rows),
                    *_custom_endpoint_reasoning(
                        [
                            m.model_copy(update={"value": keyed_custom_pick(m.byok_provider or m.provider, m.value)})
                            for m in custom_models
                        ]
                    ),
                ],
                "providers": [*response.providers, *(p for p in custom_providers if p.slug not in slugs)],
            }
        )
    if not listing_missing:
        with _byok_user_catalog_lock:
            cache[username] = (signature, now, response)
    return response


class UsageEntryResponse(BaseModel):
    """One row of the wallet usage ledger."""

    id: str = Field(description="Stable row id.")
    at: str = Field(description="ISO-8601 instant the entry was recorded.")
    label: str = Field(description="Human label for the row (a run name, 'Top-up', etc.).")
    model: str | None = Field(default=None, description="Model id for a run row, else null.")
    cents: int = Field(description="Signed delta in cents: negative for a spend.")
    kind: str = Field(description="Entry kind: 'run', 'topup', or 'grant'.")


class PricingTermsResponse(BaseModel):
    """The platform's live pricing terms, so client estimates never hardcode them."""

    usage_markup: float = Field(description="Multiplier on provider cost for platform-paid model tokens.")
    sandbox_markup: float = Field(description="Multiplier on vendor cost for sandbox usage.")
    byok_fee_fraction: float = Field(
        description="Skynet model fee for BYOK calls, as a fraction of provider cost; currently zero."
    )
    # Installed Mac apps still read both purchase fee fields for their Buy label, so keep them.
    purchase_fee_rate: float = Field(description="Top-up service fee, as a fraction of the top-up amount.")
    purchase_fee_fixed_cents: int = Field(description="Flat top-up service fee, in cents.")


def _pricing_terms() -> PricingTermsResponse:
    """Snapshot the current pricing terms from the billing modules.

    Returns:
        The current markups, BYOK fee fraction (zero), and top-up fee.
    """
    return PricingTermsResponse(
        usage_markup=usage_markup(),
        sandbox_markup=sandbox_markup(),
        byok_fee_fraction=BYOK_FEE_FRACTION,
        purchase_fee_rate=PURCHASE_FEE_RATE,
        purchase_fee_fixed_cents=PURCHASE_FEE_FIXED_CENTS,
    )


class WalletResponse(BaseModel):
    """The caller's wallet: spendable balance and recent ledger."""

    balance_cents: int = Field(description="Spendable balance in cents.")
    usage: list[UsageEntryResponse] = Field(default_factory=list, description="Most-recent-first ledger rows.")
    pricing: PricingTermsResponse = Field(default_factory=_pricing_terms)


class UsageDayResponse(BaseModel):
    """One day's billed run spend, in cents."""

    date: str = Field(description="Calendar day (YYYY-MM-DD, UTC).")
    billed_cents: int = Field(description="Gross run spend billed that day, in cents.")
    runs: int = Field(default=0, description="Billed runs (debited ledger rows) that day.")
    input_tokens: int = Field(default=0, description="Measured input tokens behind that day's billed runs.")
    output_tokens: int = Field(default=0, description="Measured output tokens behind that day's billed runs.")
    cache_read_tokens: int = Field(default=0, description="Cache-read tokens, a part of the input tokens.")
    cache_write_tokens: int = Field(default=0, description="Cache-write tokens, a part of the input tokens.")
    reasoning_tokens: int = Field(default=0, description="Reasoning tokens, a part of the output tokens.")
    input_cost_micro_usd: int = Field(default=0, description="Billed cost of uncached input tokens, in micro-USD.")
    cache_read_cost_micro_usd: int = Field(default=0, description="Billed cost of cache-read tokens, in micro-USD.")
    cache_write_cost_micro_usd: int = Field(default=0, description="Billed cost of cache-write tokens, in micro-USD.")
    output_cost_micro_usd: int = Field(
        default=0, description="Billed cost of output tokens, reasoning included, in micro-USD."
    )
    cache_savings_micro_usd: int = Field(
        default=0, description="Cost the cache-read tokens saved against the plain input price, in micro-USD."
    )
    hour_start: str | None = Field(
        default=None, description="Start of the hour bucket (ISO-8601, UTC, milliseconds); null for a day bucket."
    )


class UsageModelResponse(BaseModel):
    """One model's share of run spend over the window."""

    model: str | None = Field(default=None, description="Model id, or null for runs without one.")
    cents: int = Field(description="Gross run spend billed to this model, in cents.")
    runs: int = Field(description="Billed runs attributed to this model.")
    input_tokens: int = Field(default=0, description="Measured input tokens behind this model's billed runs.")
    output_tokens: int = Field(default=0, description="Measured output tokens behind this model's billed runs.")
    cache_read_tokens: int = Field(default=0, description="Cache-read tokens, a part of the input tokens.")
    cache_write_tokens: int = Field(default=0, description="Cache-write tokens, a part of the input tokens.")
    reasoning_tokens: int = Field(default=0, description="Reasoning tokens, a part of the output tokens.")
    input_cost_micro_usd: int = Field(default=0, description="Billed cost of uncached input tokens, in micro-USD.")
    cache_read_cost_micro_usd: int = Field(default=0, description="Billed cost of cache-read tokens, in micro-USD.")
    cache_write_cost_micro_usd: int = Field(default=0, description="Billed cost of cache-write tokens, in micro-USD.")
    output_cost_micro_usd: int = Field(
        default=0, description="Billed cost of output tokens, reasoning included, in micro-USD."
    )
    cache_savings_micro_usd: int = Field(
        default=0, description="Cost the cache-read tokens saved against the plain input price, in micro-USD."
    )


class UsageResponse(BaseModel):
    """Date-ranged usage rollup for the billing Usage dashboard."""

    start: str = Field(description="ISO-8601 inclusive window start.")
    end: str = Field(description="ISO-8601 inclusive window end.")
    billed_cents: int = Field(description="Gross run spend billed across the window, in cents.")
    runs: int = Field(description="Billed runs across the window.")
    by_day: list[UsageDayResponse] = Field(default_factory=list, description="Per-day spend series, ascending by date.")
    by_model: list[UsageModelResponse] = Field(
        default_factory=list, description="Per-model spend series, descending by spend."
    )
    entries: list[UsageEntryResponse] = Field(
        default_factory=list, description="Most-recent-first raw ledger rows in the window."
    )
    resolution: Literal["hour", "day"] = Field(
        default="day", description="'hour' for a window of one day or less, which also fills by_hour."
    )
    by_hour: list[UsageDayResponse] = Field(
        default_factory=list, description="Per-hour spend series from the window start, ascending; hour windows only."
    )


class BillingAddressResponse(BaseModel):
    line1: str | None = None
    line2: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None


class PaymentMethodResponse(BaseModel):
    id: str
    type: str
    brand: str | None = None
    last4: str | None = None
    exp_month: int | None = None
    exp_year: int | None = None
    is_default: bool = False
    holder_name: str | None = None


# Edit a saved payment method. Expiry is applied only when both month and year
# are sent; a null holder name leaves the stored name unchanged.
class PaymentMethodUpdateRequest(BaseModel):
    exp_month: int | None = Field(default=None, ge=1, le=12)
    exp_year: int | None = Field(default=None, ge=2000, le=2100)
    holder_name: str | None = Field(default=None, max_length=200)
    make_default: bool = False


class BillingProfileResponse(BaseModel):
    available: bool
    has_customer: bool
    email: str | None = None
    name: str | None = None
    phone: str | None = None
    address: BillingAddressResponse = Field(default_factory=BillingAddressResponse)
    payment_methods: list[PaymentMethodResponse] = Field(default_factory=list)


def _profile_response(snapshot: BillingProfileSnapshot) -> BillingProfileResponse:
    """Map a service billing-profile snapshot onto the API response model.

    Args:
        snapshot: Stripe-backed profile read by the billing service.

    Returns:
        The response with masked payment-method metadata.
    """
    return BillingProfileResponse(
        available=snapshot.available,
        has_customer=snapshot.has_customer,
        email=snapshot.email,
        name=snapshot.name,
        phone=snapshot.phone,
        address=BillingAddressResponse(
            line1=snapshot.address.line1,
            line2=snapshot.address.line2,
            city=snapshot.address.city,
            state=snapshot.address.state,
            postal_code=snapshot.address.postal_code,
            country=snapshot.address.country,
        ),
        payment_methods=[
            PaymentMethodResponse(
                id=method.id,
                type=method.type,
                brand=method.brand,
                last4=method.last4,
                exp_month=method.exp_month,
                exp_year=method.exp_year,
                is_default=method.is_default,
                holder_name=method.holder_name,
            )
            for method in snapshot.payment_methods
        ],
    )


class BillingTransactionResponse(BaseModel):
    id: str
    at: str
    amount: int
    currency: str
    status: str
    cents: int | None = None
    pack_id: str | None = None
    document_url: str | None = None


class BillingTransactionsResponse(BaseModel):
    available: bool
    entries: list[BillingTransactionResponse] = Field(default_factory=list)


# Request to start a top-up checkout: either a named pack (starter/plus/pro)
# or a custom amount in cents. Exactly one of the two selects the purchase;
# ``cents`` wins when both are sent. A page loaded before the credits-to-cents
# rename still sends ``credits``, so that name is accepted too.
class CheckoutRequest(BaseModel):
    pack_id: str | None = Field(default=None, description="Top-up pack to buy: 'starter', 'plus', or 'pro'.")
    cents: int | None = Field(
        default=None,
        ge=CUSTOM_CENTS_MIN,
        le=CUSTOM_CENTS_MAX,
        validation_alias=AliasChoices("cents", "credits"),
        description="Custom top-up amount in US cents, instead of a pack.",
    )


class PortalSessionRequest(BaseModel):
    flow: Literal["manage", "payment_method"] = "manage"


class CheckoutSessionResponse(BaseModel):
    """A hosted Stripe URL the client should redirect the browser to."""

    url: str = Field(description="Absolute Stripe-hosted Checkout or portal URL.")


# The in-page Stripe card form that the Mac app shows (Stripe Embedded Checkout).
class EmbeddedCheckoutResponse(BaseModel):
    client_secret: str = Field(description="Client secret of the embedded Checkout Session.")
    publishable_key: str = Field(description="Stripe publishable key that loads the form.")


class WebhookAck(BaseModel):
    """Acknowledgement that a webhook event was received and applied."""

    received: bool = Field(description="Always true once the event was verified and applied.")


class ProviderKeyResponse(BaseModel):
    """One stored BYOK provider connection as the settings UI sees it — never the secret."""

    id: str = Field(description="Stable handle for the connection.")
    provider: str = Field(description="Provider slug the connection belongs to (e.g. 'openai').")
    label: str | None = Field(default=None, description="Optional user-facing name for the connection.")
    last4: str = Field(description="Masked tail of the secret, for recognition without revealing it.")
    api_base: str | None = Field(default=None, description="Optional custom endpoint the connection targets.")
    status: str = Field(description="Verification state: 'unverified', 'verified', or 'invalid'.")
    added_at: str = Field(description="ISO-8601 instant the connection was saved.")
    disabled: bool = Field(default=False, description="Whether the key is turned off; runs never use a disabled key.")
    sort_order: int = Field(
        default=0, description="Place of the key in the account's key order; runs use the first enabled key."
    )
    shown_length: int = Field(default=0, description="How long the masked key looks: rounded down and capped.")

    @classmethod
    def from_view(cls, view: ProviderKeyView) -> ProviderKeyResponse:
        """Build the response from the vault's masked view.

        Args:
            view: The vault's secret-free view of one key.

        Returns:
            The masked response.
        """
        return cls(
            id=view.id,
            provider=view.provider,
            label=view.label,
            last4=view.last4,
            api_base=view.api_base,
            status=view.status,
            added_at=view.added_at,
            disabled=view.disabled,
            sort_order=view.sort_order,
            shown_length=view.shown_length,
        )


class ProviderKeysResponse(BaseModel):
    """The caller's stored BYOK provider keys, masked."""

    keys: list[ProviderKeyResponse] = Field(
        default_factory=list,
        description="Stored keys in key order; a provider can have many keys, and deleted keys are not listed.",
    )
    openrouter_oauth_available: bool = Field(
        default=False, description="Whether 'Continue with OpenRouter' can mint and store a key on this deployment."
    )


class OpenRouterOAuthStartResponse(BaseModel):
    """Where to send the browser to connect an OpenRouter account."""

    authorize_url: str = Field(description="OpenRouter sign-in URL carrying the PKCE challenge and callback.")


# Body for the signed-in finish step. The state is the encrypted payload from
# the start step; Fernet tokens are several hundred characters long.
class OpenRouterOAuthFinishRequest(BaseModel):
    state: str = Field(min_length=1, max_length=4096)
    code: str = Field(min_length=1, max_length=2048)


# Request to save (or rotate) a provider's BYOK connection. The secret is
# encrypted at rest the instant it lands and is never returned. ``api_base`` and
# ``params`` let a connection target any OpenAI-compatible host; ``api_base`` is
# required when the provider slug is not a known BYOK provider.
class SaveProviderKeyRequest(BaseModel):
    # The limits match the column sizes, so a long value is a 422, not a database error (SKY-958).
    provider: str = Field(max_length=32, description="Provider slug to save the connection for (e.g. 'anthropic').")
    secret: str = Field(description="The plaintext provider key; stored encrypted, never echoed back.")
    label: str | None = Field(default=None, max_length=120, description="Optional user-facing name for the connection.")
    api_base: str | None = Field(
        default=None, max_length=255, description="Optional custom endpoint; required for an unknown provider."
    )
    params: dict[str, Any] = Field(
        default_factory=dict, description="Optional extra LiteLLM kwargs for the connection."
    )


# Request to add one more BYOK key (SKY-958). It never replaces a saved key, so
# an account can keep many keys for one provider.
class AddProviderKeyRequest(SaveProviderKeyRequest):
    disabled: bool = Field(default=False, description="Save the key turned off, so runs skip it.")


# Request to change one key by id. Omitted fields stay as they are. A new
# secret is encrypted and verified again; ``api_base`` goes with the secret,
# and a new secret without ``api_base`` keeps the stored endpoint.
class UpdateProviderKeyRequest(BaseModel):
    label: str | None = Field(
        default=None, max_length=120, description="New user-facing name; an empty string or null removes it."
    )
    disabled: bool | None = Field(default=None, description="Turn the key off (true) or on (false).")
    secret: str | None = Field(default=None, description="New plaintext key; stored encrypted, never echoed back.")
    api_base: str | None = Field(
        default=None, max_length=255, description="Custom endpoint for the new secret; needs a secret."
    )


# Request to put the caller's keys in a new order. Keys that are not listed
# follow the listed ones in their current order.
class ReorderProviderKeysRequest(BaseModel):
    ids: list[Annotated[str, Field(max_length=32)]] = Field(description="Key ids in the new order.", max_length=200)


def _mac_agent_wallet(engine: Any, username: str) -> dict[str, Any]:
    """Return the Mac agent's wallet: the linked hosted balance, never the local credit.

    Args:
        engine: Local database that holds the hosted link.
        username: The signed-in local user.

    Returns:
        ``{"linked": true, "hosted_balance_cents", "low_balance"}`` when hosted
        answers. With no link (or a revoked one), or when hosted does not
        answer, a ``message`` and no amount.
    """
    not_linked = {
        "linked": False,
        "message": f"No {APP_NAME} account is linked to this computer; sign in to see the balance.",
    }
    if hosted_link.link_status(engine, username) is None:
        return not_linked
    try:
        result = hosted_link.hosted_get(engine, username, "/desktop/v1/balance")
    except DomainError as exc:
        if exc.status_code in (401, 409):
            return not_linked
        return {
            "linked": True,
            "balance_available": False,
            "message": f"{APP_NAME} did not answer, so the balance is unavailable right now.",
        }
    return {
        "linked": True,
        "hosted_balance_cents": int(result.get("available_cents") or 0),
        "low_balance": bool(result.get("low_balance")),
    }


def create_billing_router(*, job_store) -> APIRouter:
    """Build the prepaid-balance billing router.

    Args:
        job_store: Job-store instance whose ORM engine backs the billing tables.

    Returns:
        A FastAPI ``APIRouter`` exposing wallet, usage, pack checkout, and the
        Stripe webhook receiver.
    """
    router = APIRouter()
    service = StripeBillingService(engine=job_store.engine)
    vault = ProviderKeyVault(engine=job_store.engine)
    # The Mac app's wallet holds the local run credit, which the wizard's budget
    # check needs but which is not money. Its agent reads the linked hosted
    # balance from /billing/wallet/agent instead. On the web, the agent also
    # reads /billing/wallet/agent, which returns only the newest ledger rows,
    # so the web wallet page keeps the full list on /billing/wallet (SKY-798).
    local = settings.local_mode

    def sync_keys(username: str, min_interval: float = 0.0) -> None:
        """Sync the Mac app's keys with the linked account (SKY-1363).

        A no-op on hosted and on a Mac that is not linked.

        Args:
            username: The local user.
            min_interval: See :func:`byok_sync.sync_keys`.
        """
        if local and byok_sync.sync_keys(job_store.engine, username, min_interval=min_interval):
            _invalidate_byok_user_catalog(username)

    def push_keys(tasks: BackgroundTasks, username: str) -> None:
        """Sync the Mac app's keys after the answer, so a key write does not wait for hosted.

        Args:
            tasks: The request's background tasks.
            username: The local user.
        """
        if local:
            tasks.add_task(sync_keys, username)

    def wallet_response(username: str, usage_rows: int | None = None) -> WalletResponse:
        """Build the caller's wallet: one balance and the newest ledger rows.

        Args:
            username: Caller whose wallet is read.
            usage_rows: Most ledger rows to return, or ``None`` for all of them.

        Returns:
            The wallet snapshot; zeros when the caller has no billing row.
        """
        snapshot = service.get_wallet(username)
        return WalletResponse(
            balance_cents=snapshot.grant_remaining + snapshot.paid_balance_cents,
            usage=[
                UsageEntryResponse(
                    id=row.id,
                    at=row.at,
                    label=row.label,
                    model=row.model,
                    cents=row.cents,
                    kind=row.kind,
                )
                for row in snapshot.usage[:usage_rows]
            ],
        )

    @router.get(
        "/billing/wallet",
        response_model=WalletResponse,
        operation_id="get_local_wallet" if local else "get_wallet",
        summary="Return the caller's wallet",
    )
    def get_wallet(user: AuthenticatedUserDep) -> WalletResponse:
        """Return the caller's spendable balance and recent ledger.

        Args:
            user: Authenticated caller whose wallet is read.

        Returns:
            The wallet snapshot; zeros when the caller has no billing row.
        """
        return wallet_response(user.username)

    if not local:

        @router.get(
            "/billing/wallet/agent",
            response_model=WalletResponse,
            operation_id="get_wallet_for_agent",
            summary="Return the caller's balance and newest usage rows",
            tags=["agent"],
        )
        def get_agent_wallet(user: AuthenticatedUserDep) -> WalletResponse:
            """Return the caller's spendable balance and its three newest ledger rows.

            Args:
                user: Authenticated caller whose wallet is read.

            Returns:
                The wallet snapshot with at most ``AGENT_WALLET_USAGE_ROWS`` rows.
            """
            return wallet_response(user.username, AGENT_WALLET_USAGE_ROWS)

    else:

        @router.get(
            "/billing/wallet/agent",
            operation_id="get_wallet_for_agent",
            summary="Return the balance of the linked Skynet account",
            tags=["agent"],
        )
        def get_mac_agent_wallet(user: AuthenticatedUserDep) -> dict[str, Any]:
            """Return the linked hosted balance, or a sign-in note with no amount.

            Args:
                user: The signed-in local user.

            Returns:
                See :func:`_mac_agent_wallet`.
            """
            return _mac_agent_wallet(job_store.engine, user.username)

    @router.get(
        "/billing/usage",
        response_model=UsageResponse,
        summary="Return a date-ranged usage rollup for the caller",
    )
    def get_usage(
        user: AuthenticatedUserDep,
        start: str | None = None,
        end: str | None = None,
        tz: str | None = None,
    ) -> UsageResponse:
        """Return the caller's usage rollup over an optional date window.

        ``start``/``end`` are ISO-8601 instants; an omitted or unparseable bound
        defaults the window to the last :data:`USAGE_DEFAULT_WINDOW_DAYS` days
        ending now. A pure ledger read — serves on a key-less deploy (empty
        rollups for an account with no runs).

        Args:
            user: Authenticated caller whose ledger is summarized.
            start: ISO-8601 window start, or null for ``end`` minus the default window.
            end: ISO-8601 window end, or null for now.
            tz: IANA time zone for the per-day series; null or unknown means UTC.

        Returns:
            The totals, per-day, per-hour and per-model series, and recent ledger rows.
        """
        now = datetime.now(UTC)
        end_dt = _parse_instant(end, now)
        start_dt = _parse_instant(start, end_dt - timedelta(days=USAGE_DEFAULT_WINDOW_DAYS))
        snapshot = service.get_usage(user.username, start_dt, end_dt, _usage_zone(tz))
        return UsageResponse(
            start=snapshot.start,
            end=snapshot.end,
            billed_cents=snapshot.billed_cents,
            runs=snapshot.runs,
            by_day=[UsageDayResponse(**asdict(day)) for day in snapshot.by_day],
            by_model=[UsageModelResponse(**asdict(row)) for row in snapshot.by_model],
            entries=[
                UsageEntryResponse(
                    id=row.id,
                    at=row.at,
                    label=row.label,
                    model=row.model,
                    cents=row.cents,
                    kind=row.kind,
                )
                for row in snapshot.entries
            ],
            resolution="hour" if snapshot.resolution == "hour" else "day",
            by_hour=[UsageDayResponse(**asdict(row)) for row in snapshot.by_hour],
        )

    @router.get(
        "/billing/profile",
        response_model=BillingProfileResponse,
        summary="Return the caller's saved billing details and payment methods",
    )
    def get_billing_profile(user: AuthenticatedUserDep) -> BillingProfileResponse:
        """Return Stripe-backed billing details without sensitive card data.

        Args:
            user: Authenticated caller whose Stripe customer is read.

        Returns:
            Billing contact fields and masked saved payment methods.
        """
        return _profile_response(service.get_billing_profile(user.username))

    @router.patch(
        "/billing/payment-methods/{payment_method_id}",
        response_model=BillingProfileResponse,
        summary="Edit a saved payment method or make it the default",
    )
    def update_payment_method(
        payment_method_id: str,
        body: PaymentMethodUpdateRequest,
        user: AuthenticatedUserDep,
    ) -> BillingProfileResponse:
        """Edit one of the caller's saved payment methods and return the fresh profile.

        Args:
            payment_method_id: Stripe payment method id owned by the caller.
            body: New expiry, holder name, and default flag.
            user: Authenticated owner of the payment method.

        Returns:
            The updated billing profile.
        """
        service.update_payment_method(
            user.username,
            payment_method_id,
            exp_month=body.exp_month,
            exp_year=body.exp_year,
            holder_name=body.holder_name,
            make_default=body.make_default,
        )
        return _profile_response(service.get_billing_profile(user.username))

    @router.delete(
        "/billing/payment-methods/{payment_method_id}",
        response_model=BillingProfileResponse,
        summary="Remove a saved payment method",
    )
    def remove_payment_method(payment_method_id: str, user: AuthenticatedUserDep) -> BillingProfileResponse:
        """Detach one of the caller's saved payment methods and return the fresh profile.

        Args:
            payment_method_id: Stripe payment method id owned by the caller.
            user: Authenticated owner of the payment method.

        Returns:
            The updated billing profile.
        """
        service.remove_payment_method(user.username, payment_method_id)
        return _profile_response(service.get_billing_profile(user.username))

    @router.get(
        "/billing/transactions",
        response_model=BillingTransactionsResponse,
        summary="Return the caller's Stripe purchase history",
    )
    def get_billing_transactions(
        user: AuthenticatedUserDep,
        start: str | None = None,
        end: str | None = None,
    ) -> BillingTransactionsResponse:
        """Return completed top-up purchases over an optional date window.

        Args:
            user: Authenticated caller whose Stripe purchases are read.
            start: ISO-8601 window start, or null for the default window.
            end: ISO-8601 window end, or null for now.

        Returns:
            Most-recent-first purchases with receipt or invoice links.
        """
        now = datetime.now(UTC)
        end_dt = _parse_instant(end, now)
        start_dt = _parse_instant(start, end_dt - timedelta(days=USAGE_DEFAULT_WINDOW_DAYS))
        snapshot = service.get_transactions(user.username, start_dt, end_dt)
        return BillingTransactionsResponse(
            available=snapshot.available,
            entries=[
                BillingTransactionResponse(
                    id=entry.id,
                    at=entry.at,
                    amount=entry.amount,
                    currency=entry.currency,
                    status=entry.status,
                    cents=entry.cents,
                    pack_id=entry.pack_id,
                    document_url=entry.document_url,
                )
                for entry in snapshot.entries
            ],
        )

    @router.post(
        "/billing/checkout",
        response_model=CheckoutSessionResponse,
        summary="Start a Stripe Checkout session for a top-up pack or custom amount",
    )
    def create_checkout(body: CheckoutRequest, user: AuthenticatedUserDep) -> CheckoutSessionResponse:
        """Create a one-time Checkout session for a top-up pack or custom amount.

        Args:
            body: The pack — or custom amount in cents — to buy.
            user: Authenticated buyer; the top-up lands on their balance via webhook.

        Returns:
            The hosted Checkout URL to redirect the buyer to.

        Raises:
            DomainError: 400 when neither a pack nor a custom amount is given.
        """
        if body.cents is not None:
            url = service.create_custom_checkout(user.username, body.cents)
        elif body.pack_id:
            url = service.create_pack_checkout(user.username, body.pack_id)
        else:
            raise DomainError("billing.invalid_amount", status=400)
        return CheckoutSessionResponse(url=url)

    @router.post(
        "/billing/embedded-checkout",
        response_model=EmbeddedCheckoutResponse,
        summary="Start an in-page Stripe Checkout form for a top-up pack or custom amount",
    )
    def create_embedded_checkout(body: CheckoutRequest, user: AuthenticatedUserDep) -> EmbeddedCheckoutResponse:
        """Create a one-time embedded Checkout session that the desktop app shows in its own page.

        The same webhook as the hosted checkout credits the wallet.

        Args:
            body: The pack, or custom amount in cents, to buy.
            user: Authenticated buyer; the top-up lands on their balance via webhook.

        Returns:
            The session's client secret and the publishable key that loads the form.

        Raises:
            DomainError: 503 when no publishable key is set; 400 when neither a
                pack nor a custom amount is given.
        """
        if not settings.stripe_publishable_key:
            raise DomainError("billing.not_configured", status=503)
        if body.cents is not None:
            secret = service.create_custom_checkout(user.username, body.cents, embedded=True)
        elif body.pack_id:
            secret = service.create_pack_checkout(user.username, body.pack_id, embedded=True)
        else:
            raise DomainError("billing.invalid_amount", status=400)
        return EmbeddedCheckoutResponse(client_secret=secret, publishable_key=settings.stripe_publishable_key)

    @router.post(
        "/billing/portal",
        response_model=CheckoutSessionResponse,
        summary="Open Stripe-hosted billing and payment-method management",
    )
    def create_billing_portal(
        body: PortalSessionRequest,
        user: AuthenticatedUserDep,
    ) -> CheckoutSessionResponse:
        """Create a customer portal session for the authenticated account.

        Args:
            body: Portal destination: general management or payment-method update.
            user: Authenticated account whose Stripe customer is managed.

        Returns:
            The hosted Customer Portal URL.
        """
        url = service.create_portal_session(
            user.username,
            payment_method_update=body.flow == "payment_method",
        )
        return CheckoutSessionResponse(url=url)

    @router.post(
        "/billing/webhook",
        response_model=WebhookAck,
        include_in_schema=False,
        summary="Receive and apply a Stripe webhook event",
    )
    async def stripe_webhook(request: Request) -> WebhookAck:
        """Verify a Stripe webhook signature and apply the event idempotently.

        Unauthenticated by design: authenticity comes from the Stripe signature
        over the raw request body, not a bearer token.

        Args:
            request: Raw request; its body and ``Stripe-Signature`` header are
                read directly (the signature is over the unparsed bytes).

        Returns:
            An acknowledgement once the event is verified and applied.
        """
        payload = await request.body()
        signature = request.headers.get("stripe-signature")
        service.handle_webhook(payload, signature)
        return WebhookAck(received=True)

    @router.get(
        "/billing/byok/keys",
        response_model=ProviderKeysResponse,
        summary="List the caller's stored BYOK provider keys (masked)",
    )
    def list_provider_keys(user: AuthenticatedUserDep) -> ProviderKeysResponse:
        """Return the caller's stored BYOK keys as masked, secret-free views.

        A pure DB read — no decryption, no provider call — so it serves even when
        the vault key is unconfigured. A linked desktop app first pulls the
        account's keys.

        Args:
            user: Authenticated caller whose keys are listed.

        Returns:
            The masked keys in key order.
        """
        sync_keys(user.username, BYOK_PULL_INTERVAL_SECONDS)
        return _keys_response(user.username)

    def _keys_response(username: str) -> ProviderKeysResponse:
        """Build the masked list of an account's keys.

        Args:
            username: Account whose keys are listed.

        Returns:
            The masked keys in key order.
        """
        return ProviderKeysResponse(
            keys=[ProviderKeyResponse.from_view(view) for view in vault.list_keys(username).keys],
            openrouter_oauth_available=openrouter_oauth.oauth_available(),
        )

    @router.get(
        "/billing/byok/models",
        response_model=ModelCatalogResponse,
        summary="List models available through the caller's verified BYOK connections",
    )
    def list_byok_models(
        user: AuthenticatedUserDep,
        chat: bool = Query(default=False, description="Also list the custom endpoint models that only a chat can run."),
    ) -> ModelCatalogResponse:
        """Return static BYOK models plus models fetched from custom endpoints.

        Args:
            user: Authenticated owner of the stored connections.
            chat: Whether the chat's model menu asks.

        Returns:
            The account-scoped BYOK model catalog.
        """
        sync_keys(user.username, BYOK_PULL_INTERVAL_SECONDS)
        return byok_catalog_for_user(vault, user.username, endpoint_models=chat)

    @router.put(
        "/billing/byok/keys",
        response_model=ProviderKeyResponse,
        summary="Save (or rotate) a BYOK provider key; encrypt at rest and verify on entry",
    )
    def save_provider_key(
        body: SaveProviderKeyRequest, user: AuthenticatedUserDep, tasks: BackgroundTasks
    ) -> ProviderKeyResponse:
        """Encrypt and store a provider secret, verifying it on entry.

        The secret is encrypted before it touches the database and never echoed
        back; the response carries only the masked tail and the entry-time verify
        verdict.

        Args:
            body: The provider slug and its plaintext secret.
            user: Authenticated owner of the key.
            tasks: Background tasks; a linked desktop app syncs the key after the answer.

        Returns:
            The masked, verified view of the stored key.
        """
        view = vault.save_key(
            user.username,
            body.provider,
            body.secret,
            label=body.label,
            api_base=body.api_base,
            params=body.params,
        )
        _invalidate_byok_user_catalog(user.username)
        push_keys(tasks, user.username)
        return ProviderKeyResponse.from_view(view)

    @router.post(
        "/billing/byok/keys",
        response_model=ProviderKeyResponse,
        status_code=201,
        summary="Add one more BYOK key; encrypt at rest and verify on entry",
    )
    def add_provider_key(
        body: AddProviderKeyRequest, user: AuthenticatedUserDep, tasks: BackgroundTasks
    ) -> ProviderKeyResponse:
        """Encrypt, verify and store a new key after the caller's other keys.

        Unlike the PUT route, this never replaces a saved key, so the caller
        can keep many keys for one provider.

        Args:
            body: The provider slug, its plaintext secret and options.
            user: Authenticated owner of the key.
            tasks: Background tasks; a linked desktop app syncs the key after the answer.

        Returns:
            The masked, verified view of the new key.
        """
        view = vault.add_key(
            user.username,
            body.provider,
            body.secret,
            label=body.label,
            api_base=body.api_base,
            params=body.params,
            disabled=body.disabled,
        )
        _invalidate_byok_user_catalog(user.username)
        push_keys(tasks, user.username)
        return ProviderKeyResponse.from_view(view)

    @router.post(
        "/billing/byok/keys/reorder",
        response_model=ProviderKeysResponse,
        summary="Put the caller's BYOK keys in a new order",
    )
    def reorder_provider_keys(body: ReorderProviderKeysRequest, user: AuthenticatedUserDep) -> ProviderKeysResponse:
        """Reorder the caller's keys; runs use the first enabled key of a provider.

        Args:
            body: Key ids in the new order.
            user: Authenticated owner of the keys.

        Returns:
            The caller's masked keys in the new order.
        """
        vault.reorder_keys(user.username, body.ids)
        _invalidate_byok_user_catalog(user.username)
        return _keys_response(user.username)

    @router.patch(
        "/billing/byok/keys/{key_id}",
        response_model=ProviderKeyResponse,
        summary="Change one BYOK key: label, on or off, or a new secret",
    )
    def update_provider_key(
        key_id: str, body: UpdateProviderKeyRequest, user: AuthenticatedUserDep, tasks: BackgroundTasks
    ) -> ProviderKeyResponse:
        """Change one stored key by id.

        Args:
            key_id: Id of the key to change.
            body: The fields to change.
            user: Authenticated owner of the key.
            tasks: Background tasks; a linked desktop app syncs the key after the answer.

        Returns:
            The masked view of the changed key.
        """
        sent = body.model_fields_set
        # An explicit null endpoint means "use the default endpoint", which
        # only goes with a new secret, like any other endpoint.
        if "api_base" in sent and body.secret is None:
            raise DomainError("billing.byok_endpoint_needs_secret", status=400, provider=key_id)
        view = vault.update_key(
            user.username,
            key_id,
            label=body.label or None,
            clear_label="label" in sent and not body.label,
            disabled=body.disabled,
            secret=body.secret,
            api_base=body.api_base,
            keep_api_base="api_base" not in sent,
        )
        _invalidate_byok_user_catalog(user.username)
        push_keys(tasks, user.username)
        return ProviderKeyResponse.from_view(view)

    @router.post(
        "/billing/byok/keys/{key_id}/verify",
        response_model=ProviderKeyResponse,
        summary="Re-run the verify probe against a stored BYOK key",
    )
    def verify_provider_key(key_id: str, user: AuthenticatedUserDep) -> ProviderKeyResponse:
        """Re-verify a stored provider key and persist the fresh verdict.

        Used to re-check a key saved while the provider was unreachable (status
        stuck at ``unverified``). Decrypts the secret only for the probe. The
        path segment is a key id; a provider slug still works for old clients
        and means that provider's first active key.

        Args:
            key_id: Key id, or provider slug whose first active key is re-verified.
            user: Authenticated owner of the key.

        Returns:
            The masked view carrying the fresh verification status.
        """
        view = vault.verify_key(user.username, key_id)
        _invalidate_byok_user_catalog(user.username)
        return ProviderKeyResponse.from_view(view)

    def _openrouter_callback_url(request: Request) -> str:
        """Resolve the OpenRouter OAuth callback URL for this deployment.

        Args:
            request: The incoming request, used when no explicit URI is set.

        Returns:
            The absolute callback URL, before the encrypted state is appended.
        """
        return settings.openrouter_oauth_redirect_uri or str(request.url_for("openrouter_oauth_callback"))

    def _providers_redirect(error: str | None = None) -> RedirectResponse:
        """Send the browser back to the Settings providers tab, optionally with an error.

        Args:
            error: Domain error code to surface, if connecting failed.

        Returns:
            A 303 redirect into the frontend.
        """
        params = {"settings": "providers"}
        if error:
            params["byok_error"] = error
        return RedirectResponse(f"{settings.app_public_url.rstrip('/')}/?{urlencode(params)}", status_code=303)

    @router.post(
        "/billing/byok/openrouter/oauth/start",
        response_model=OpenRouterOAuthStartResponse,
        summary="Begin 'Continue with OpenRouter', which mints a BYOK key via PKCE",
    )
    def start_openrouter_oauth(request: Request, user: AuthenticatedUserDep) -> OpenRouterOAuthStartResponse:
        """Mint the OpenRouter sign-in URL the browser should visit.

        Args:
            request: Incoming request, for deriving the callback URL.
            user: Authenticated caller connecting their account.

        Returns:
            The authorize URL.

        Raises:
            DomainError: 503 when the vault is not configured.
        """
        return OpenRouterOAuthStartResponse(
            authorize_url=openrouter_oauth.build_authorize_url(user.username, _openrouter_callback_url(request))
        )

    @router.get(
        "/billing/byok/openrouter/oauth/callback",
        name="openrouter_oauth_callback",
        include_in_schema=False,
    )
    def openrouter_oauth_callback(code: str | None = None, state: str | None = None) -> RedirectResponse:
        """Pass the state and code to the web app, which finishes the sign-in.

        This route has no session, because auth is a bearer header. So it
        trades no code itself: the signed-in finish route checks that the
        caller started the sign-in, which blocks an account-link hijack.

        Args:
            code: Authorization code from OpenRouter.
            state: The encrypted state minted at start.

        Returns:
            A redirect with an error code, or with the state and code in the
            URL fragment, which the browser does not send to any server.
        """
        if not code or not state:
            return _providers_redirect("billing.openrouter_oauth_failed")
        fragment = urlencode({"oauth_flow": "openrouter", "oauth_state": state, "oauth_code": code})
        return RedirectResponse(
            f"{settings.app_public_url.rstrip('/')}/?{urlencode({'settings': 'providers'})}#{fragment}",
            status_code=303,
        )

    @router.post(
        "/billing/byok/openrouter/oauth/finish",
        status_code=204,
        summary="Finish 'Continue with OpenRouter' and save the minted key",
    )
    def finish_openrouter_oauth(
        body: OpenRouterOAuthFinishRequest, user: AuthenticatedUserDep, tasks: BackgroundTasks
    ) -> Response:
        """Trade the code for a key when the caller started this sign-in.

        OpenRouter mints the key once, and the code cannot be traded again. So
        a probe with no verdict, after one retry, still stores the key as
        ``unverified``; only a key that OpenRouter rejects is refused.

        Args:
            body: The state and code from the callback.
            user: Authenticated caller.
            tasks: Background tasks; a linked desktop app syncs the key after the answer.

        Returns:
            An empty 204 answer.

        Raises:
            DomainError: 400 for a forged or expired state, or a refused code;
                403 when another user started the sign-in; 400 when OpenRouter
                rejects the minted key; 503 when the vault is not configured.
        """
        payload = openrouter_oauth.parse_state(body.state)
        if payload["u"] != user.username:
            raise DomainError("billing.openrouter_oauth_state_invalid", status=403)
        key = openrouter_oauth.exchange_code(body.code, payload["v"])
        vault.save_key(user.username, openrouter_oauth.PROVIDER, key, keep_unverified=True)
        _invalidate_byok_user_catalog(user.username)
        push_keys(tasks, user.username)
        return Response(status_code=204)

    @router.delete(
        "/billing/byok/keys/{key_id}",
        response_model=ProviderKeysResponse,
        summary="Forget a stored BYOK provider key",
    )
    def remove_provider_key(key_id: str, user: AuthenticatedUserDep, tasks: BackgroundTasks) -> ProviderKeysResponse:
        """Forget one stored key and return the remaining keys.

        The path segment is a key id; a provider slug still works for old
        clients and means that provider's first active key. Idempotent:
        removing a key that is not stored is a no-op. Returns the post-removal
        list so the client can re-render without a second round-trip.

        Args:
            key_id: Key id, or provider slug whose first active key is removed.
            user: Authenticated owner of the key.
            tasks: Background tasks; a linked desktop app syncs the delete after the answer.

        Returns:
            The caller's remaining masked keys.
        """
        vault.remove_key(user.username, key_id)
        _invalidate_byok_user_catalog(user.username)
        push_keys(tasks, user.username)
        return _keys_response(user.username)

    return router
