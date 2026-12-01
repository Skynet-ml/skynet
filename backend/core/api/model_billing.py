"""Canonicalize per-model billing sources before setup or submission."""

from __future__ import annotations

from typing import Any

from ..billing.byok_bridge import BYOK_ROUTES_KEY, payload_uses_token_source
from ..billing.byok_upstreams import OPENROUTER, resolve_upstream
from ..billing.operation_pricing import UnpricedOperationError
from ..billing.provider_routing import provider_body, without_provider
from ..config import settings
from ..constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED, TOKEN_SOURCE_SUBSCRIPTION
from ..local.cli_catalog import parse_subscription_model_id
from ..models import BlackboxRunRequest
from ..models.common import ModelConfig
from ..models.unified import UnifiedModels
from ..sandbox.bridge import provider_offered
from ..service_gateway.optimization.unified.metric_model import resolve_metric_model
from .errors import DomainError

# The Mac app's own sandbox runtime; a hosted deployment runs only Vercel.
LOCAL_EXECUTION_RUNTIME = "docker"


def request_model_configs(
    payload: BlackboxRunRequest,
) -> list[ModelConfig]:
    """Return every executable model config carried by a submission.

    Args:
        payload: Repository run request.

    Returns:
        Model configs in execution order.
    """
    if payload.scorer.kind == "python":
        models = UnifiedModels(
            reflection_model=payload.reflection_model_settings,
            metric_model=payload.scorer.model,
            task_model=payload.task_model_settings,
            extra_reflection_models=payload.extra_reflection_model_settings,
        )
        if models.reflection_model.token_source is None:
            models.reflection_model.token_source = payload.token_source
        error = resolve_metric_model(models, str(payload.scorer.metric_code or ""))
        if error:
            raise DomainError(error, status=422)
        payload.scorer.model = models.metric_model
    return [
        config
        for config in (
            payload.task_model_settings,
            payload.reflection_model_settings,
            *payload.extra_reflection_model_settings,
            payload.scorer.model,
        )
        if config is not None
    ]


def routes_through_openrouter(config: ModelConfig) -> bool:
    """Report whether a model's calls go to OpenRouter, the only host that reads ``provider`` routing.

    Args:
        config: A model config with its normalized ``token_source``.

    Returns:
        True for a managed model and for a BYOK model on an OpenRouter key.
    """
    if config.token_source == TOKEN_SOURCE_MANAGED:
        return True
    if config.token_source != TOKEN_SOURCE_BYOK:
        return False
    try:
        return resolve_upstream(config.model_dump()) == OPENROUTER
    except UnpricedOperationError:
        return False


def normalize_model_token_sources(
    payload: BlackboxRunRequest,
) -> tuple[list[ModelConfig], dict[str, str]]:
    """Resolve legacy job-level sources into explicit per-model sources.

    The run-level source becomes ``byok`` or ``subscription`` when every model
    uses it, and ``managed`` otherwise. In local mode a
    ``subscription/<cli>/<slug>`` name is a subscription model on that CLI,
    whatever source the request names.

    Args:
        payload: Repository run request to normalize in place.

    Returns:
        The model configs and their normalized model-to-source billing map.

    Raises:
        DomainError: When one model id is assigned conflicting sources, or a
            model sets ``provider_routing`` but its calls do not go to OpenRouter.
    """
    configs = request_model_configs(payload)
    sources: dict[str, str] = {}
    for config in configs:
        # The agent wizard submits a listed /models/for-agent name with no source.
        subscription = parse_subscription_model_id(config.normalized_identifier()) if settings.local_mode else None
        if subscription is not None:
            config.token_source = TOKEN_SOURCE_SUBSCRIPTION
            config.cli_provider = subscription[0]
        source = config.token_source or payload.token_source
        config.token_source = source
        config.base_url = None
        # Route candidates come only from the vault (SKY-959), never from the client.
        for field in ("api_key", "api_base", "base_url", BYOK_ROUTES_KEY):
            config.extra.pop(field, None)
        if source == TOKEN_SOURCE_MANAGED:
            config.byok_provider = None
        if provider_body(config.provider_routing) and not routes_through_openrouter(config):
            raise DomainError("submission.byok_route_unsupported", status=422)
        # Only provider_routing sets OpenRouter's provider field, never a raw extra_body (SKY-961).
        config.extra = without_provider(config.extra)
        model = config.normalized_identifier()
        existing = sources.get(model)
        if existing is not None and existing != source:
            raise DomainError("submission.validation_failed", status=400)
        sources[model] = source
    payload.token_source = TOKEN_SOURCE_MANAGED
    for uniform in (TOKEN_SOURCE_BYOK, TOKEN_SOURCE_SUBSCRIPTION):
        if sources and all(source == uniform for source in sources.values()):
            payload.token_source = uniform
    return configs, sources


def enforce_local_mode_sources(
    payload: BlackboxRunRequest,
    requested_source: str,
    model_configs: list[ModelConfig],
) -> None:
    """Keep subscription runs in local mode and managed runs out of it.

    A subscription model or a host-CLI proposer runs on the user's own Mac, so
    a hosted deployment has no way to serve it. The Mac app has no managed
    model routing, so a managed model there could never run.
    Every setup check and run passes here before paid work, so this is also
    where a sandbox provider the deployment does not offer is refused.

    Args:
        payload: The submission or setup check, read for its proposer's ``host_cli``.
        requested_source: The run-level ``token_source`` before normalization,
            which folds ``subscription`` into ``managed``.
        model_configs: Executable configs with normalized per-model sources.

    Raises:
        DomainError: 422 ``sandbox.provider_unavailable`` for a sandbox
            provider this deployment does not offer;
            422 ``models.subscription_local_only`` outside local mode;
            422 ``local.not_available`` for a Docker execution or proposer
            runtime outside local mode;
            422 ``models.managed_unavailable_local`` in local mode.
    """
    if not provider_offered(settings, getattr(payload, "sandbox_provider", None)):
        raise DomainError("sandbox.provider_unavailable", status=422)
    sources = {config.token_source for config in model_configs}
    optimizer = getattr(payload, "optimizer", None)
    proposer = getattr(payload, "proposer", None) or getattr(optimizer, "proposer", None)
    host_cli = getattr(proposer, "host_cli", None) is not None
    if not settings.local_mode:
        if TOKEN_SOURCE_SUBSCRIPTION in sources or requested_source == TOKEN_SOURCE_SUBSCRIPTION or host_cli:
            raise DomainError("models.subscription_local_only", status=422)
        runtimes = (getattr(payload, "execution_runtime", None), getattr(payload, "proposer_runtime", None))
        if LOCAL_EXECUTION_RUNTIME in runtimes:
            raise DomainError("local.not_available", status=422)
        return
    if TOKEN_SOURCE_MANAGED in sources:
        raise DomainError("models.managed_unavailable_local", status=422)


def enforce_raw_local_mode_sources(payload: dict[str, Any]) -> None:
    """Refuse subscription work outside local mode before a payload is typed.

    An Anything evaluation check is not validated into a request, so its raw
    model configs and proposer are read directly.

    Args:
        payload: Raw run or setup payload.

    Raises:
        DomainError: 422 ``sandbox.provider_unavailable`` for a sandbox
            provider this deployment does not offer;
            422 ``models.subscription_local_only`` outside local mode
            when a model uses a subscription or the proposer names a host CLI;
            422 ``local.not_available`` for a Docker execution or proposer
            runtime.
    """
    if not provider_offered(settings, payload.get("sandbox_provider")):
        raise DomainError("sandbox.provider_unavailable", status=422)
    if settings.local_mode:
        return
    requested = str(payload.get("token_source") or TOKEN_SOURCE_MANAGED)
    optimizer = payload.get("optimizer")
    proposer = payload.get("proposer") or (optimizer.get("proposer") if isinstance(optimizer, dict) else None)
    host_cli = isinstance(proposer, dict) and proposer.get("host_cli") is not None
    if (
        requested == TOKEN_SOURCE_SUBSCRIPTION
        or host_cli
        or payload_uses_token_source(payload, TOKEN_SOURCE_SUBSCRIPTION, default_token_source=requested)
    ):
        raise DomainError("models.subscription_local_only", status=422)
    if LOCAL_EXECUTION_RUNTIME in (payload.get("execution_runtime"), payload.get("proposer_runtime")):
        raise DomainError("local.not_available", status=422)
