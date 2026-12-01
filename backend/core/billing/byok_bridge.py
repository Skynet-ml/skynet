"""Bridge that hands a BYOK user's stored provider key to the run path.

The run path turns a model string into a ``dspy.LM`` in
``service_gateway.language_models.build_language_model``, which authenticates
with whatever ``api_key`` rides in the ModelConfig's ``extra``. A managed run
gets that key from process env vars; a BYOK run must get it from the user's
encrypted vault. This module is the single seam that injects it: the parent
worker calls :func:`inject_byok_connections` on the raw payload dict just before
it spawns the run subprocess, so the resolved key travels into the child — and
the grid threads it fans out — as ordinary pickled data. A contextvar could not
cross either the process or the thread-pool boundary.

Secrets are injected into the in-memory payload only, after it is loaded from
storage and before the subprocess starts, so a plaintext key is never persisted:
the stored job overview keeps the ``strip_api_key`` invariant.
"""

from __future__ import annotations

import re
from typing import Any

from ..api.errors import DomainError
from ..constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ..models.common import ModelConfig
from .byok_upstreams import ProviderUpstream, byok_model_prefix, resolve_upstream
from .byok_vault import (
    ProviderKeyVault,
    ResolvedConnection,
    RoutePlan,
    byok_provider_for_litellm,
    safe_connection_params,
)
from .operation_pricing import UnpricedOperationError

# Payload keys holding ModelConfig blocks. Runs persist their configs under the
# field *aliases* (``model_settings`` → ``"model_config"``); grids use the plain
# list field names. The Anything task role reaches the parent model gateway even
# though it never reaches ``build_language_model`` directly.
_RUN_MODEL_KEYS = ("model_config", "task_model_config", "reflection_model_config")
_GRID_MODEL_LIST_KEYS = ("generation_models", "reflection_models", "extra_reflection_model_configs")

# ``extra`` field that carries a BYOK model's route candidates, in order, to the
# protected model gateway (SKY-959). Each entry is a key (``api_key``,
# ``base_url``) or the managed route (``managed``, ``model``). The gateway pops
# it before the guest sees the config.
BYOK_ROUTES_KEY = "_skynet_byok_routes"

# ``extra`` field of an in-process config that lists the allowed models of the
# key it carries (SKY-960). A side call on another model reads it, so the key
# never carries a model it does not allow. ``build_language_model`` pops it.
BYOK_ALLOWED_MODELS_KEY = "_skynet_byok_allowed_models"

# Vault slug -> the vendor name OpenRouter uses for the same lab's models. The
# managed catalog keeps no such map. Hosts (Groq, Together, Fireworks and the
# like) and Meta name models in their own way, so they get no managed route.
_OPENROUTER_VENDORS = {
    "openai": "openai",
    "anthropic": "anthropic",
    "google": "google",
    "xai": "x-ai",
    "deepseek": "deepseek",
    "mistral": "mistralai",
    "moonshot": "moonshotai",
    "cohere": "cohere",
    "minimax": "minimax",
    "zai": "z-ai",
}
# LiteLLM's Anthropic ids carry a date or ``-latest`` and dash versions
# (``claude-sonnet-4-5-20250929``); OpenRouter writes ``claude-sonnet-4.5``.
_ANTHROPIC_SUFFIX_RE = re.compile(r"-(?:\d{8}|latest)$")
_ANTHROPIC_VERSION_RE = re.compile(r"(?<=\d)-(?=\d(?:-|$))")


# The route list is a tuple of this type, never a plain list. Client JSON can
# only make plain lists, so the gateway uses a list only when this bridge built
# it from the vault. A forged list cannot add the managed route that a key's
# mode forbids, or carry its own key and endpoint.
class ByokRoutes(tuple):
    """Route candidates that the BYOK bridge built from the vault."""

    __slots__ = ()


def strip_byok_routes(payload_dict: dict[str, Any]) -> None:
    """Remove any route list from every model config of a payload, in place.

    Args:
        payload_dict: A payload that may carry client model configs.
    """
    for cfg in _model_config_dicts(payload_dict):
        extra = cfg.get("extra")
        if isinstance(extra, dict):
            extra.pop(BYOK_ROUTES_KEY, None)


def provider_slug_for_model(name: str) -> str | None:
    """Return the provider slug prefixing a LiteLLM model string, or ``None``.

    ``"openai/gpt-4o"`` → ``"openai"``; ``"anthropic/claude-3-5-sonnet"`` →
    ``"anthropic"``. A bare model with no ``provider/`` prefix yields ``None``,
    since there is no provider to resolve a BYOK key for.

    Args:
        name: The model identifier from a ModelConfig.

    Returns:
        The leading provider segment, or ``None`` when the string carries none.
    """
    stripped = (name or "").strip().strip("/")
    if "/" not in stripped:
        return None
    return stripped.split("/", 1)[0] or None


def byok_prefix_routable(prefix: str | None, provider: str, *, api_base: str | None) -> bool:
    """Decide whether a model prefix can be served through a saved connection.

    Native IDs can contain namespaces that resemble other providers. A custom
    ``api_base`` accepts the ``openai/`` prefix the custom catalog emits.

    Args:
        prefix: The model string's LiteLLM provider prefix, or ``None`` for a
            bare id (which carries nothing to contradict the connection).
        provider: The vault slug of the connection that will authenticate it.
        api_base: The connection's custom endpoint, if any.

    Returns:
        ``True`` when the connection can route the model.
    """
    if prefix is None:
        return True
    if byok_provider_for_litellm(prefix) == provider:
        return True
    return bool(api_base) and prefix == "openai"


def byok_upstream_routable(prefix: str | None, provider: str, upstream: ProviderUpstream | None) -> bool:
    """Apply the custom endpoint prefix exception only to custom upstreams.

    Args:
        prefix: Model provider prefix, or None for a bare model.
        provider: Saved connection provider.
        upstream: Resolved provider route, if supported by the protected gateway.

    Returns:
        Whether the connection can route the model.
    """
    return byok_prefix_routable(
        prefix, provider, api_base=upstream.base_url if upstream is not None and upstream.slug == "custom" else None
    )


def _model_config_dicts(payload_dict: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect the ModelConfig sub-dicts a run/grid payload carries.

    Args:
        payload_dict: The raw persisted payload for a run or grid submission.

    Returns:
        Every ModelConfig block present, across the run and grid shapes.
    """
    configs: list[dict[str, Any]] = []
    for key in _RUN_MODEL_KEYS:
        cfg = payload_dict.get(key)
        if isinstance(cfg, dict):
            configs.append(cfg)
    # A black-box scorer's ``llm()`` model lives under ``scorer``.
    scorer = payload_dict.get("scorer")
    if isinstance(scorer, dict) and isinstance(scorer.get("model"), dict):
        configs.append(scorer["model"])
    for key in _GRID_MODEL_LIST_KEYS:
        entries = payload_dict.get(key)
        if isinstance(entries, list):
            configs.extend(cfg for cfg in entries if isinstance(cfg, dict))
    return configs


def payload_uses_token_source(payload_dict: dict[str, Any], source: str, *, default_token_source: str) -> bool:
    """Return whether any payload ModelConfig resolves to ``source``.

    Args:
        payload_dict: Raw run or grid payload.
        source: Source to find (``managed`` or ``byok``).
        default_token_source: Legacy job-level source used when a config omits it.

    Returns:
        True when at least one config uses the requested source.
    """
    return any((cfg.get("token_source") or default_token_source) == source for cfg in _model_config_dicts(payload_dict))


def managed_model_names(payload_dict: dict[str, Any], *, default_token_source: str) -> list[str]:
    """Return the names of the payload's models that run on the managed route.

    Args:
        payload_dict: Raw run, grid or preview payload.
        default_token_source: Legacy job-level source used when a config omits it.

    Returns:
        The model names, in payload order, without repeats.
    """
    names = [
        str(cfg.get("name") or "")
        for cfg in _model_config_dicts(payload_dict)
        if (cfg.get("token_source") or default_token_source) == TOKEN_SOURCE_MANAGED
    ]
    return list(dict.fromkeys(name for name in names if name))


def resolve_byok_model_config(model_config: ModelConfig, *, username: str, vault: ProviderKeyVault) -> ModelConfig:
    """Return a model config with its verified BYOK connection injected.

    Args:
        model_config: Config to resolve; managed configs pass through unchanged.
        username: Account that owns the stored connection.
        vault: Encrypted connection vault.

    Returns:
        A copied config carrying the decrypted runtime key and endpoint, and
        the key's allowed models under :data:`BYOK_ALLOWED_MODELS_KEY` when
        the key does not serve every model.

    Raises:
        ValueError: When a BYOK config has no verified matching connection.
    """
    if model_config.token_source != TOKEN_SOURCE_BYOK:
        return model_config
    provider = (model_config.byok_provider or "").strip()
    if not provider:
        prefix = provider_slug_for_model(model_config.normalized_identifier())
        if prefix is not None:
            provider = byok_provider_for_litellm(prefix)
    name = model_config.normalized_identifier()
    if not provider or not vault.has_verified_connection(username, provider, name):
        raise ValueError(provider)
    payload = {"model_config": model_config.model_dump(mode="json")}
    inject_byok_connections(payload, username=username, vault=vault)
    # An in-process ``dspy.LM`` sends with its own key and never switches.
    payload["model_config"]["extra"].pop(BYOK_ROUTES_KEY, None)
    run_key = next((key for key in vault.run_keys(username, model=name) if key.provider == provider), None)
    if run_key is not None and run_key.allowed_models is not None:
        payload["model_config"]["extra"][BYOK_ALLOWED_MODELS_KEY] = list(run_key.allowed_models)
    return ModelConfig.model_validate(payload["model_config"])


def inject_byok_connections(
    payload_dict: dict[str, Any],
    *,
    username: str,
    vault: ProviderKeyVault,
    default_token_source: str = TOKEN_SOURCE_BYOK,
) -> None:
    """Stamp vault connections onto the BYOK ModelConfigs in a payload, in place.

    For each ModelConfig, resolve the provider from its model string and look up
    the account's connection in the vault, then set ``extra['api_key']`` (plus the
    connection's ``api_base`` and extra ``params`` when present). With many keys
    for one provider, the vault gives the first enabled key by ``sort_order``;
    disabled and deleted keys are never used.
    ``build_language_model`` already forwards ``extra`` into the ``dspy.LM`` call,
    so the key reaches the provider with no further wiring. A config whose model
    carries no ``provider/`` prefix is left untouched (nothing to resolve).

    Args:
        payload_dict: The raw run/grid payload, mutated in place.
        username: Account the run bills to (the vault owner).
        vault: The provider-key vault to resolve connections from.
        default_token_source: Legacy job-level source for configs without one.

    Raises:
        ValueError: When a model's provider has no saved connection — the run
            cannot authenticate, so it is failed with a clear message rather than
            silently falling back to a platform key.
        DomainError: 400 ``billing.byok_model_not_served`` when the model's
            prefix names a provider the chosen connection cannot route to.
    """
    strip_byok_routes(payload_dict)
    for cfg in _model_config_dicts(payload_dict):
        if (cfg.get("token_source") or default_token_source) != TOKEN_SOURCE_BYOK:
            continue
        configured_provider = str(cfg.get("byok_provider") or "").strip() or None
        prefix = byok_model_prefix(cfg.get("name", ""), configured_provider)
        if prefix is None and configured_provider is None:
            continue
        # The model id carries a LiteLLM prefix (``gemini``, ``together_ai``);
        # the user saved their key under the vault slug (``google``,
        # ``together``). Bridge the two so the lookup hits.
        provider = configured_provider or byok_provider_for_litellm(prefix or "")
        resolved = vault.resolve_connection(username, provider, cfg.get("name") or None)
        if resolved is None:
            raise ValueError(
                f"No saved {provider} connection for {cfg.get('name')} on this account. "
                "Add one in Settings → Providers to run with your own key."
            )
        extra = cfg.get("extra")
        extra = {} if not isinstance(extra, dict) else safe_connection_params(extra)
        try:
            upstream = resolve_upstream(
                {**cfg, "byok_provider": provider, "base_url": resolved.api_base, "extra": extra}
            )
        except UnpricedOperationError as error:
            raise DomainError(error.code or "submission.byok_provider_unsupported", status=400) from error
        prefix = byok_model_prefix(cfg.get("name", ""), configured_provider, custom=upstream.slug == "custom")
        if not byok_upstream_routable(prefix, provider, upstream):
            raise DomainError(
                "billing.byok_model_not_served",
                status=400,
                model=str(cfg.get("name", "")),
                provider=provider,
            )
        routes = _route_candidates(cfg, resolved, provider, configured_provider, custom=upstream.slug == "custom")
        cfg["extra"] = extra
        extra.update(safe_connection_params(resolved.params))
        extra["api_key"] = resolved.secret
        if routes is not None:
            extra[BYOK_ROUTES_KEY] = routes
        if resolved.api_base:
            cfg["base_url"] = resolved.api_base
        else:
            cfg.pop("base_url", None)


def attach_byok_routes(
    payload_dict: dict[str, Any],
    *,
    username: str,
    vault: ProviderKeyVault,
    default_token_source: str = TOKEN_SOURCE_BYOK,
) -> None:
    """Add the route candidates to BYOK configs that already carry a verified key.

    The protected setup path resolves one verified key per config. This adds
    the other verified keys and the managed route, in the order the key modes
    set (SKY-959), so the model gateway can move a refused call on.

    Args:
        payload_dict: The prepared payload, mutated in place.
        username: Account that owns the keys.
        vault: The provider-key vault.
        default_token_source: Legacy job-level source for configs without one.
    """
    strip_byok_routes(payload_dict)
    for cfg in _model_config_dicts(payload_dict):
        if (cfg.get("token_source") or default_token_source) != TOKEN_SOURCE_BYOK:
            continue
        provider = str(cfg.get("byok_provider") or "").strip()
        extra = cfg.get("extra")
        # Only a config that setup already gave a key gets routes; any other
        # config keeps the error (or the skip) that the setup path chose.
        if not provider or not isinstance(extra, dict) or not extra.get("api_key"):
            continue
        resolved = vault.resolve_connection(username, provider, cfg.get("name") or None, verified_only=True)
        if resolved is None:
            continue
        try:
            custom = resolve_upstream(cfg).slug == "custom"
        except UnpricedOperationError:
            continue
        routes = _route_candidates(cfg, resolved, provider, provider, custom=custom)
        if routes is not None:
            extra[BYOK_ROUTES_KEY] = routes


def _route_candidates(
    cfg: dict[str, Any],
    resolved: ResolvedConnection,
    provider: str,
    configured_provider: str | None,
    *,
    custom: bool,
) -> ByokRoutes | None:
    """Build a BYOK config's route candidates from the vault's route plan.

    Args:
        cfg: The model config, before the key is stamped on it.
        resolved: The vault's answer, with its route plan.
        provider: The vault slug of the keys.
        configured_provider: The config's explicit ``byok_provider``, if any.
        custom: The run key uses a custom endpoint.

    Returns:
        Keys, then the managed route when the modes allow it, then fallback
        keys; or ``None`` when there is only one candidate, or the vault gave
        no plan.
    """
    plan = getattr(resolved, "plan", None)
    if not isinstance(plan, RoutePlan):
        return None
    name = str(cfg.get("name") or "")

    def keys(connections: tuple[ResolvedConnection, ...]) -> list[dict[str, Any]]:
        """Return the entries of the keys that can serve this model.

        Args:
            connections: Keys from the plan, in order.

        Returns:
            One entry for each key whose endpoint can route the model.
        """
        entries = []
        for connection in connections:
            try:
                # An empty ``extra`` matches the gateway's inputs: setup strips
                # ``extra.model`` (a reserved connection field) before the
                # gateway reads it, so neither side resolves with it.
                upstream = resolve_upstream(
                    {**cfg, "byok_provider": provider, "base_url": connection.api_base, "extra": {}}
                )
            except UnpricedOperationError:
                continue
            prefix = byok_model_prefix(name, configured_provider, custom=upstream.slug == "custom")
            if byok_upstream_routable(prefix, provider, upstream):
                entries.append({"api_key": connection.secret, "base_url": connection.api_base})
        return entries

    routes = keys(plan.keys)
    # A custom endpoint serves its own models, which the managed catalog does not name.
    managed_model = None if custom or not plan.managed else _managed_model(name, provider, configured_provider)
    if managed_model is not None:
        routes.append({"managed": True, "model": managed_model})
    routes += keys(plan.fallbacks)
    return ByokRoutes(routes) if len(routes) > 1 else None


def _managed_model(name: str, provider: str, configured_provider: str | None) -> str | None:
    """Return the OpenRouter slug of a BYOK model, for its managed route.

    Args:
        name: The model config's name.
        provider: The vault slug of the keys.
        configured_provider: The config's explicit ``byok_provider``, if any.

    Returns:
        The ``vendor/model`` slug the managed route prices and sends, or
        ``None`` when the provider has no known OpenRouter vendor name.
    """
    stripped = name.strip().strip("/")
    if provider == "openrouter":
        return stripped.removeprefix("openrouter/")
    prefix = byok_model_prefix(stripped, configured_provider)
    vendor = _OPENROUTER_VENDORS.get(byok_provider_for_litellm(prefix) if prefix else provider)
    if vendor is None:
        return None
    model = (stripped.split("/", 1)[1] if prefix else stripped).lower()
    if vendor == "anthropic":
        model = _ANTHROPIC_VERSION_RE.sub(".", _ANTHROPIC_SUFFIX_RE.sub("", model))
    return f"{vendor}/{model}"
