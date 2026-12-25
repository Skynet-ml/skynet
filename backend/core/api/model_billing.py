"""Canonicalize per-model billing sources before setup or submission."""

from __future__ import annotations

from typing import Any

from ..billing.byok_bridge import BYOK_ROUTES_KEY, payload_uses_token_source
from ..billing.byok_upstreams import OPENROUTER, resolve_upstream
from ..billing.operation_pricing import UnpricedOperationError
from ..billing.provider_routing import provider_body, without_provider
from ..config import settings
from ..constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ..models import BlackboxRunRequest
from ..models.common import ModelConfig
from ..models.unified import UnifiedModels
from ..sandbox.bridge import provider_offered
from ..service_gateway.optimization.unified.metric_model import (
    cli_metric_model,
    resolve_blackbox_metric_model_dict,
    resolve_metric_model,
)
from .errors import DomainError
from .run_refusal import failure_reason, run_refused

# The Mac app's own sandbox runtime; a hosted deployment runs only Vercel.
LOCAL_EXECUTION_RUNTIME = "docker"

# The CLI subscription source that SKY-1208 removed. An untyped payload can
# still name it, so the raw check refuses it by name.
_REMOVED_TOKEN_SOURCE = "subscription"


def request_model_configs(
    payload: BlackboxRunRequest,
) -> list[ModelConfig]:
    """Return every executable model config carried by a submission.

    Args:
        payload: Repository run request.

    Returns:
        Model configs in execution order.
    """
    # The user's CLI answers the metric's calls, so no API model is derived for them.
    raw = payload.model_dump(include={"metric_model", "proposer", "scorer", "reflection_model_settings"}, by_alias=True)
    by_cli = cli_metric_model(raw) is not None
    main_model = payload.reflection_model_settings
    if main_model is None:
        error = resolve_blackbox_metric_model_dict(raw)
        if error:
            raise DomainError(error, status=422)
        # A run on the user's CLI needs no API model, but its metric can still have one of its own.
        if payload.scorer.model is not None and payload.scorer.model.token_source is None:
            payload.scorer.model.token_source = payload.token_source
    elif payload.scorer.kind == "python" and not by_cli:
        models = UnifiedModels(
            reflection_model=main_model,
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

    The run-level source becomes ``byok`` when every model uses it, and
    ``managed`` otherwise.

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
            cause = f"The model {model} has two payment sources. Use one source for each model."
            raise run_refused([failure_reason(cause)], status=400)
        sources[model] = source
    uniform_byok = bool(sources) and all(source == TOKEN_SOURCE_BYOK for source in sources.values())
    payload.token_source = TOKEN_SOURCE_BYOK if uniform_byok else TOKEN_SOURCE_MANAGED
    return configs, sources


def enforce_local_mode_sources(
    payload: BlackboxRunRequest,
    requested_source: str,
    model_configs: list[ModelConfig],
) -> None:
    """Keep local runtimes out of a hosted deployment and managed runs out of local mode.

    The Mac app has no managed model routing, so a managed model there could never run.
    Every setup check and run passes here before paid work, so this is also
    where a sandbox provider the deployment does not offer is refused.

    Args:
        payload: The submission or setup check, read for its runtimes and sandbox provider.
        requested_source: The run-level ``token_source`` before normalization.
        model_configs: Executable configs with normalized per-model sources.

    Raises:
        DomainError: 422 ``sandbox.provider_unavailable`` for a sandbox
            provider this deployment does not offer;
            422 ``local.not_available`` for a Docker execution or proposer
            runtime outside local mode;
            422 ``models.managed_unavailable_local`` in local mode.
    """
    if not provider_offered(settings, getattr(payload, "sandbox_provider", None)):
        raise DomainError("sandbox.provider_unavailable", status=422)
    sources = {config.token_source for config in model_configs}
    if not settings.local_mode:
        runtimes = (getattr(payload, "execution_runtime", None), getattr(payload, "proposer_runtime", None))
        if LOCAL_EXECUTION_RUNTIME in runtimes:
            raise DomainError("local.not_available", status=422)
        return
    if TOKEN_SOURCE_MANAGED in sources:
        raise DomainError("models.managed_unavailable_local", status=422)


def enforce_raw_local_mode_sources(payload: dict[str, Any]) -> None:
    """Refuse removed or local-only work before a payload is typed.

    An Anything evaluation check is not validated into a request, so its raw
    model configs and runtimes are read directly.

    Args:
        payload: Raw run or setup payload.

    Raises:
        DomainError: 422 ``sandbox.provider_unavailable`` for a sandbox
            provider this deployment does not offer;
            422 ``submission.validation_failed`` when the run or a model names
            the removed ``subscription`` source;
            422 ``local.not_available`` for a Docker execution or proposer
            runtime.
    """
    if not provider_offered(settings, payload.get("sandbox_provider")):
        raise DomainError("sandbox.provider_unavailable", status=422)
    requested = str(payload.get("token_source") or TOKEN_SOURCE_MANAGED)
    if requested == _REMOVED_TOKEN_SOURCE or payload_uses_token_source(
        payload, _REMOVED_TOKEN_SOURCE, default_token_source=requested
    ):
        cause = f"The payment source '{_REMOVED_TOKEN_SOURCE}' does not exist anymore. Use credit or your own key."
        raise run_refused([failure_reason(cause)], status=422)
    if settings.local_mode:
        return
    if LOCAL_EXECUTION_RUNTIME in (payload.get("execution_runtime"), payload.get("proposer_runtime")):
        raise DomainError("local.not_available", status=422)
