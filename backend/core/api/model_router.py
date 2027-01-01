"""Model routing for the agent composers.

A composer that names no model runs the catalog's best-value default (see
:func:`default_model_id`), which moves with OpenRouter's live prices and
benchmarks. When the catalog flags no default (for example a gateway with no live
prices), the composer degrades to the engine's configured server default.
"""

from __future__ import annotations

import logging
import re
from typing import get_args

from ..billing.byok_bridge import byok_prefix_routable, provider_slug_for_model, resolve_byok_model_config
from ..billing.byok_upstreams import resolve_upstream
from ..billing.byok_vault import ProviderKeyVault, ProviderKeyView
from ..billing.mcp_broker import EndpointResolutionError, _pinned_address
from ..billing.operation_pricing import UnpricedOperationError
from ..config import settings
from ..constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ..local.cli_catalog import RetiredEffort
from ..local.managed_models import hosted_model_config
from ..models import ModelConfig
from ..models.common import is_subscription_model_id
from ..provider_registry import BYOK_TO_LITELLM_PROVIDER
from ..service_gateway.language_models import OWN_KEY_CALL
from .errors import DomainError
from .model_catalog import (
    REASONING_EFFORTS,
    agent_model_id,
    get_byok_catalog_cached,
    get_catalog_cached,
    narrow_models_to_served,
    probe_byok_provider_models,
    require_known_model,
    supports_effort_control,
    unpicked_effort,
)
from .routers.models import discover_models_at_endpoint

logger = logging.getLogger(__name__)

# The one BYOK provider the Mac app's composers run on: catalog ids are
# OpenRouter ids, so an OpenRouter key serves every catalog model.
_LOCAL_BYOK_PROVIDER = "openrouter"

# The retired "Auto · Intelligent" menu entry; saved conversations and
# browser prefs may still send it, so it runs the default like no pick at all.
_RETIRED_AUTO_ID = "auto:intelligent"

# An OpenRouter model id: openrouter/<vendor>/<model>. A saved-key pick is
# checked only for this shape, because the user's key pays for the turn and
# the Mac app's curated catalog is empty (it has no platform OpenRouter key).
_OPENROUTER_MODEL_ID = re.compile(r"openrouter/[^/\s]+/[^/\s]+")
# Splits a keyed menu id into its key provider and its LiteLLM id.
_KEYED_PICK_SEPARATOR = "::"
# The stored reply keeps the pick in a column of this size (``AgentMessageModel.model``).
_KEYED_PICK_MAX_CHARS = 128
# The saved connection settings that a hosted chat sends to the provider. The hosted API process makes the
# call with LiteLLM, which also reads settings that change the destination, the payer or the callbacks.
_HOSTED_CONNECTION_PARAMS = frozenset(
    {
        "extra_body",
        "extra_headers",
        "frequency_penalty",
        "max_completion_tokens",
        "max_tokens",
        "presence_penalty",
        "reasoning_effort",
        "seed",
        "stop",
        "temperature",
        "top_p",
    }
)


def default_model_id() -> str | None:
    """Return the catalog's best-value default model.

    Recomputed with every catalog refresh from OpenRouter's live prices and
    benchmarks, so the default moves to a better deal without a deploy.

    Returns:
        The default model's catalog id, or ``None`` when the catalog is
        unavailable or flags no default.
    """
    try:
        catalog = get_catalog_cached()
    except Exception:
        logger.warning("model catalog unavailable; no default model", exc_info=True)
        return None
    return next((m.value for m in catalog.models if m.is_default), None)


def route_agent_model(model: str | None) -> ModelConfig:
    """Build the generalist agent's model config from the composer's pick.

    Args:
        model: Raw ``model`` value from the request; empty runs the default.

    Returns:
        A :class:`ModelConfig` on the picked model, the catalog default, or
        the configured server default when the catalog flags none.

    Raises:
        DomainError: 422 when an explicit id is not a catalog model, or in
            local mode for any pick.
    """
    name = route_menu_model(model)
    return ModelConfig(name=name or agent_model_id(settings.generalist_agent_model))


def effective_reasoning_effort(model: str | None, requested: str | None) -> str | None:
    """Resolve the effort to send for a turn, on the model's own effort ladder.

    The menu labels "Default" with the model's catalog default level, but an
    unset effort sends OpenRouter no ``reasoning`` param, and opt-in thinkers
    (Claude, Gemini, DeepSeek) then return no reasoning at all. Sending the
    catalog default makes the label true and the thinking visible.

    An explicit pick can come from a generic ladder (the menu's fallback
    when the catalog is unavailable), and providers reject or silently remap
    levels they don't list, so it is snapped to the nearest level the model
    declares.

    Args:
        model: The model id the turn runs on, or ``None`` when the
            engine's configured default runs.
        requested: Effort the user picked explicitly, or ``None``.

    Returns:
        The requested effort, snapped onto the model's ladder when the
        catalog knows one; otherwise :func:`unpicked_effort` of the model
        (its default effort, or low for an opt-in thinker).
    """
    # A CLI's own level (``ultra`` / ``ultrathink`` / ``ultracode``) runs a hosted
    # model at its top level: "max" snaps onto the model's ladder below.
    if requested in get_args(RetiredEffort):
        requested = "max"
    if not model:
        return requested
    try:
        models = get_catalog_cached().models
    except Exception:
        return requested
    entry = next((m for m in models if m.value == model), None)
    if entry is None:
        return requested
    if not supports_effort_control(entry):
        # A model without an effort control shows no slider, so a stale pick must not reach it.
        return None
    if requested:
        return _nearest_effort(requested, entry.reasoning_efforts)
    return unpicked_effort(entry)


def _nearest_effort(requested: str, ladder: list[str] | None) -> str:
    """Snap an effort level onto a model's declared ladder.

    Args:
        requested: The level asked for.
        ladder: The model's accepted levels, weakest first; empty or ``None``
            when the model declares none.

    Returns:
        ``requested`` when the ladder lists it, is empty, or ``requested`` is
        an unknown level; otherwise the closest listed level, the stronger
        one on a tie.
    """
    if not ladder or requested in ladder or requested not in REASONING_EFFORTS:
        return requested
    rank = REASONING_EFFORTS.index(requested)
    known = [e for e in ladder if e in REASONING_EFFORTS]
    if not known:
        return requested
    return min(known, key=lambda e: (abs(REASONING_EFFORTS.index(e) - rank), -REASONING_EFFORTS.index(e)))


def _refuse_subscription_model(name: str) -> None:
    """Refuse a removed ``subscription/<cli>/<model>`` id with a 422 (SKY-1208).

    The check runs before the catalog checks, so a subscription id never
    quietly runs the default.

    Args:
        name: The stripped model name.

    Raises:
        DomainError: 422 ``models.unknown_model`` for a subscription id.
    """
    if is_subscription_model_id(name):
        raise DomainError("models.unknown_model", status=422)


def route_menu_model(model: str | None) -> str | None:
    """Resolve the composer menu's model field to the id an engine runs on.

    Args:
        model: Raw ``model`` value from the request.

    Returns:
        The validated catalog id, the catalog default when none was picked
        (or a retired / withdrawn id was sent), or ``None`` when the catalog flags no default (the engine's
        configured default runs).

    Raises:
        DomainError: 422 when an explicit id is not a catalog model; 422
            ``models.managed_unavailable_local`` in local mode for any pick.
    """
    name = str(model or "").strip()
    _refuse_subscription_model(name)
    _refuse_local_managed()
    # Saved prefs and stored conversations may still name a withdrawn model;
    # run the default instead of failing every turn with a 422.
    if name and name != _RETIRED_AUTO_ID:
        require_known_model(name)
        return name
    return default_model_id()


def is_hosted_key_pick(model: str | None) -> bool:
    """Tell whether a hosted chat's model runs on a saved key of the person who sends the message.

    Args:
        model: The composer's raw model pick.

    Returns:
        ``True`` for a ``<provider>::<model>`` pick outside local mode.
    """
    return not settings.local_mode and _KEYED_PICK_SEPARATOR in str(model or "")


def _route_hosted_key(model: str | None, *, job_store: object | None, username: str) -> ModelConfig:
    """Route a hosted chat's keyed pick onto the caller's own verified key (SKY-1708).

    It never gives a managed config: a pick that the key cannot run is an error, so no credit pays for it.

    Args:
        model: The ``<provider>::<model>`` pick.
        job_store: Job store whose engine backs the encrypted key vault.
        username: The person who sends the message, who must own the key.

    Returns:
        A BYOK config with the key and endpoint injected.

    Raises:
        DomainError: 422 ``models.unknown_model`` for a pick with no valid model id; 400
            ``billing.byok_missing_connection`` when the caller has no verified key of that provider; 400
            ``billing.byok_model_not_served`` when the model is not one of that provider; 400
            ``billing.byok_invalid_endpoint`` for a private, local or metadata address; 502
            ``billing.byok_key_unverifiable`` when the endpoint's name does not resolve; 409
            ``billing.byok_key_undecryptable``; 503 ``billing.byok_not_configured``.
    """
    pick = str(model or "").strip()
    slug, _, name = pick.partition(_KEYED_PICK_SEPARATOR)
    engine = getattr(job_store, "engine", None)
    if len(pick) > _KEYED_PICK_MAX_CHARS or engine is None or not username:
        raise DomainError("models.unknown_model", status=422)
    vault = ProviderKeyVault(engine=engine)
    # A provider slug may hold any text, so the pick is matched against the saved slugs.
    view = next(
        (
            key
            for key in vault.run_keys(username, verified_only=True)
            if pick.startswith(f"{key.provider}{_KEYED_PICK_SEPARATOR}")
        ),
        None,
    )
    if view is None:
        raise DomainError("billing.byok_missing_connection", status=400, provider=slug)
    name = pick.removeprefix(f"{view.provider}{_KEYED_PICK_SEPARATOR}")
    custom = serves_custom_endpoint(view)
    prefix = "openai" if custom else BYOK_TO_LITELLM_PROVIDER.get(view.provider, view.provider)
    # LiteLLM chooses the destination and, for some providers, the server's own credentials by this prefix.
    if provider_slug_for_model(name) != prefix:
        raise DomainError("billing.byok_model_not_served", status=400, model=name, provider=view.provider)
    if any(not part or part != part.strip() for part in name.split("/")) or (
        view.provider == _LOCAL_BYOK_PROVIDER and not _OPENROUTER_MODEL_ID.fullmatch(name)
    ):
        raise DomainError("models.unknown_model", status=422)
    config = ModelConfig(name=name, token_source=TOKEN_SOURCE_BYOK, byok_provider=view.provider)
    try:
        resolved = resolve_byok_model_config(config, username=username, vault=vault)
        if resolved.base_url != (view.api_base or None):
            raise ValueError(view.provider)
    except ValueError as exc:
        # The key was deleted, changed or failed a new check after the read above.
        raise DomainError("billing.byok_missing_connection", status=400, provider=view.provider) from exc
    if custom:
        try:
            _pinned_address(str(resolved.base_url), False, label="custom provider endpoint")
        except EndpointResolutionError as exc:
            raise DomainError("billing.byok_key_unverifiable", status=502, provider=view.provider) from exc
        except ValueError as exc:
            raise DomainError("billing.byok_invalid_endpoint", status=400, provider=view.provider) from exc
    extra = {name: value for name, value in resolved.extra.items() if name in _HOSTED_CONNECTION_PARAMS}
    extra |= {"api_key": resolved.extra["api_key"], OWN_KEY_CALL: True}
    # A saved canonical URL is the provider's own endpoint, which LiteLLM knows.
    return resolved.model_copy(update={"extra": extra, "base_url": resolved.base_url if custom else None})


def route_local_byok_model(
    model: str | None,
    *,
    job_store: object | None,
    username: str,
) -> ModelConfig | None:
    """Route a Mac composer through its saved key or its signed-in Skynet account, and a hosted chat's keyed pick.

    A hosted keyed pick runs only on the caller's own key: see :func:`_route_hosted_key`.

    An explicit pick that is not an OpenRouter id runs on the saved
    custom-endpoint key that serves it. A keyed ``openrouter::<id>`` pick runs
    on the saved OpenRouter key. A plain OpenRouter id runs on hosted using the
    linked account, and on the saved key only when no account is linked. An
    empty pick runs on the saved key when one is verified, else on hosted.
    Platform credentials never reach the Mac.

    Args:
        model: The pick after the agent engine filled an empty one.
        job_store: Job store whose engine backs the encrypted key vault.
        username: The caller, who owns the key.

    Returns:
        A BYOK config, or a scoped hosted config. None for any other hosted
        pick, with no store, or without a saved key or account link.

    Raises:
        DomainError: 422 ``models.unknown_model`` when an explicit id is not
            an OpenRouter model id and no saved custom endpoint serves it; 400 ``billing.byok_missing_connection``
            for a keyed pick with no verified key, or when the key is deleted
            after the verified-key check; 400
            ``billing.byok_model_not_served`` when the saved connection cannot
            route the model; 409 ``billing.byok_key_undecryptable`` when the
            saved key cannot be decrypted; 503 ``billing.byok_not_configured``
            when the vault key is unconfigured.
    """
    if not settings.local_mode:
        return _route_hosted_key(model, job_store=job_store, username=username) if is_hosted_key_pick(model) else None
    name = str(model or "").strip()
    _refuse_subscription_model(name)
    engine = getattr(job_store, "engine", None)
    if engine is None or not username:
        return None
    vault = ProviderKeyVault(engine=engine)
    if name and not _OPENROUTER_MODEL_ID.fullmatch(name):
        custom = _route_custom_endpoint(name, username=username, vault=vault)
        if custom is not None:
            return custom
    # The menu lists one OpenRouter model twice: under Managed with its plain id
    # and under the saved key with a keyed id (SKY-1361), so the id says where it runs.
    plain = name.removeprefix(f"{_LOCAL_BYOK_PROVIDER}{_KEYED_PICK_SEPARATOR}")
    on_key = plain != name
    name = plain
    explicit = bool(name) and name != _RETIRED_AUTO_ID
    if explicit and not _OPENROUTER_MODEL_ID.fullmatch(name):
        raise DomainError("models.unknown_model", status=422)
    verified = vault.has_verified_connection(username, _LOCAL_BYOK_PROVIDER)
    if on_key and not verified:
        raise DomainError("billing.byok_missing_connection", status=400, provider=_LOCAL_BYOK_PROVIDER)
    if not on_key and (explicit or not verified):
        # A plain id saved before SKY-1361 also lands here: it runs managed when
        # the account is linked, else on the saved key as before.
        hosted = hosted_model_config(engine, username, name if explicit else None)
        if hosted is not None or not verified:
            return hosted
    if not explicit:
        name = default_model_id() or agent_model_id()
    config = ModelConfig(name=name, token_source=TOKEN_SOURCE_BYOK, byok_provider=_LOCAL_BYOK_PROVIDER)
    try:
        resolved = resolve_byok_model_config(config, username=username, vault=vault)
    except ValueError as exc:
        # The key was deleted or failed a new check after the check above.
        raise DomainError("billing.byok_missing_connection", status=400, provider=_LOCAL_BYOK_PROVIDER) from exc
    known = get_byok_catalog_cached().models
    if not any(entry.value == name for entry in known):
        # A provider may list a new model before LiteLLM's registry includes it.
        listing = probe_byok_provider_models(_LOCAL_BYOK_PROVIDER, str(resolved.extra.get("api_key") or ""))
        served = narrow_models_to_served(_LOCAL_BYOK_PROVIDER, known, listing or {}, byok_provider=_LOCAL_BYOK_PROVIDER)
        if not any(entry.value == name for entry in served):
            raise DomainError("models.unknown_model", status=422)
    return resolved


def serves_custom_endpoint(view: ProviderKeyView) -> bool:
    """Return whether a run can use a saved key's URL as a custom endpoint.

    The catalog and the route share this rule, so the Mac app lists a model
    only when its own key runs it. A run refuses a foreign URL on a provider
    with a fixed endpoint, and that provider's own URL is not a custom one.

    Args:
        view: The saved key.

    Returns:
        ``True`` when the key's URL resolves to a custom endpoint.
    """
    if not view.api_base:
        return False
    try:
        upstream = resolve_upstream(
            {"name": "openai/custom", "byok_provider": view.provider, "base_url": view.api_base}
        )
    except UnpricedOperationError:
        return False
    return upstream.slug == "custom"


def custom_endpoint_model_value(provider: str, model_id: str) -> str | None:
    """Return the catalog id of a model that a custom endpoint lists.

    The catalog and the route share this shape, so the route can find a pick
    in an endpoint's listing.

    Args:
        provider: The saved key's provider slug.
        model_id: The raw id from the endpoint's listing.

    Returns:
        The ``openai/``- or ``openrouter/``-prefixed id, or ``None`` for an empty id.
    """
    bare = model_id.strip().strip("/")
    if not bare:
        return None
    prefix = "openrouter" if provider == "openrouter" else "openai"
    return f"{prefix}/{bare.removeprefix(f'{prefix}/')}"


def keyed_custom_pick(provider: str, value: str) -> str:
    """Return the Mac app's menu id of a custom endpoint's model, which names its key.

    Two saved keys can list one model under one LiteLLM id. The provider in
    the menu id gives each key its own row, and the route runs that row on
    that key only.

    Args:
        provider: The saved key's provider slug.
        value: The model's LiteLLM id, from :func:`custom_endpoint_model_value`.

    Returns:
        The ``<provider>::<value>`` menu id.
    """
    return f"{provider}{_KEYED_PICK_SEPARATOR}{value}"


def _endpoint_lists(name: str, *, provider: str, username: str, vault: ProviderKeyVault) -> bool:
    """Return whether a provider's saved custom endpoint lists a model.

    Args:
        name: The model id, as the local key catalog lists it.
        provider: The saved key's provider slug.
        username: The caller, who owns the key.
        vault: The encrypted key vault.

    Returns:
        ``True`` when the endpoint's own listing has the model; ``False``
        also when the key cannot be decrypted or the endpoint gives no listing.
    """
    try:
        key = vault.resolve_connection(username, provider, name, verified_only=True)
    except DomainError as exc:
        # One broken key must not block a model that another key serves.
        logger.warning("BYOK connection %s is unusable for a custom endpoint pick: %s", provider, exc.code)
        return False
    if key is None or not key.api_base:
        return False
    listing = discover_models_at_endpoint(key.api_base, key.secret, limit=None)
    return any(custom_endpoint_model_value(provider, model_id) == name for model_id in listing.models)


def _route_custom_endpoint(name: str, *, username: str, vault: ProviderKeyVault) -> ModelConfig | None:
    """Route a pick onto the caller's verified custom-endpoint key that serves it.

    A custom endpoint lists its own models, so the curated catalog and the
    OpenRouter listing do not check the pick; the endpoint refuses an id it
    does not serve. A menu id from :func:`keyed_custom_pick` runs on the key
    it names. An older id without a key runs on the first endpoint that
    lists it, because every endpoint's ids share the ``openai/`` prefix.

    Args:
        name: The explicit model id, as the local key catalog lists it.
        username: The caller, who owns the key.
        vault: The encrypted key vault.

    Returns:
        A BYOK config with the key and endpoint injected, or ``None`` when no
        verified custom-endpoint key serves the pick.

    Raises:
        DomainError: 400 ``billing.byok_missing_connection`` when the key is
            deleted or fails a new check after it was found.
    """
    # A provider slug may hold any text, so the id is matched against the saved
    # slugs instead of split at the separator.
    owner = next(
        (
            key.provider
            for key in vault.run_keys(username, verified_only=True)
            if name.startswith(f"{key.provider}{_KEYED_PICK_SEPARATOR}")
        ),
        None,
    )
    if owner is not None:
        name = name.removeprefix(f"{owner}{_KEYED_PICK_SEPARATOR}")
    prefix = provider_slug_for_model(name)
    # The custom catalog always emits a prefixed id; a bare id (for example
    # the retired "auto:intelligent") must keep its default route.
    if prefix is None:
        return None
    views = [
        key
        for key in vault.run_keys(username, verified_only=True, model=name)
        if serves_custom_endpoint(key)
        and byok_prefix_routable(prefix, key.provider, api_base=key.api_base)
        and owner in (None, key.provider)
    ]
    if owner is None and len(views) > 1:
        # A generator, so the search stops at the first endpoint that lists the pick.
        listed = (key for key in views if _endpoint_lists(name, provider=key.provider, username=username, vault=vault))
        view = next(listed, None)
    else:
        view = next(iter(views), None)
    if view is None:
        return None
    config = ModelConfig(name=name, token_source=TOKEN_SOURCE_BYOK, byok_provider=view.provider)
    try:
        return resolve_byok_model_config(config, username=username, vault=vault)
    except ValueError as exc:
        raise DomainError("billing.byok_missing_connection", status=400, provider=view.provider) from exc


def metering_token_source(model_config: ModelConfig | None) -> str:
    """Return the billing source a composer turn is metered under.

    Args:
        model_config: The turn's resolved config, or ``None`` off the BYOK route.

    Returns:
        ``byok`` for a BYOK config; else ``managed``.
    """
    if model_config is not None and model_config.token_source == TOKEN_SOURCE_BYOK:
        return TOKEN_SOURCE_BYOK
    return TOKEN_SOURCE_MANAGED


def _refuse_local_managed() -> None:
    """Refuse a managed model in local mode.

    Catalog ids and the catalog and server defaults all run on
    managed OpenRouter, and the Mac app has no managed key, so a turn sent
    there fails with a 401. A saved OpenRouter key takes the BYOK route
    instead (see :func:`route_local_byok_model`).

    Raises:
        DomainError: 422 ``models.managed_unavailable_local`` in local mode.
    """
    if settings.local_mode:
        raise DomainError("models.managed_unavailable_local", status=422)
