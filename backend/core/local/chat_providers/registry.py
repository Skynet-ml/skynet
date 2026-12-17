"""Find the host CLI chat providers and parse ``<provider_id>/<model>`` composer picks.

Each adapter module in this package exports ``PROVIDER`` (a ``ProviderFactory``).
A module that does not exist, or exports no ``PROVIDER``, adds no provider, so
one missing adapter never breaks the chat. ``acp_registry`` adds one
``acp:<id>`` provider per public ACP registry agent; a dedicated adapter's id
never collides with these.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from typing import Any

from core.local.chat_providers import acp_registry
from core.local.chat_providers.base import ROLLBACK_CAPABILITIES, ProviderFactory

logger = logging.getLogger(__name__)

_MODULES = (
    "claude",
    "codex",
    "acp",
    "antigravity",
    "gemini",
    "kiro",
    "copilot",
    "opencode",
    "pi",
    "muse",
    "fx",
)
# A CLI that hangs on its model list must not hold the model menu.
_LIST_TIMEOUT_SECONDS = 20.0


def _load() -> dict[str, ProviderFactory]:
    """Import every adapter module and collect its ``PROVIDER``.

    Returns:
        The providers by ``provider_id``, in ``_MODULES`` order.
    """
    found: dict[str, ProviderFactory] = {}
    for name in _MODULES:
        module_name = f"{__package__}.{name}"
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as error:
            if error.name != module_name:
                raise
            continue
        provider = getattr(module, "PROVIDER", None)
        if provider is not None:
            found[provider.provider_id] = provider
    for provider in acp_registry.providers():
        found.setdefault(provider.provider_id, provider)
    return found


PROVIDERS: dict[str, ProviderFactory] = _load()


def resolve(pick: str | None) -> tuple[ProviderFactory, str] | None:
    """Split a composer pick into its provider and the provider-local model id.

    Args:
        pick: The composer's model pick, ``<provider_id>/<model>``.

    Returns:
        The provider and the model id, or ``None`` when no registered provider has the prefix.
    """
    prefix, _, model = str(pick or "").strip().partition("/")
    provider = PROVIDERS.get(prefix)
    if provider is None or not model:
        return None
    return provider, model


def cannot_roll_back(pick: str | None) -> bool:
    """Tell whether a pick names a host CLI that cannot take back turns, as T3's Muse.

    Args:
        pick: The composer's model pick.

    Returns:
        Whether a registered provider runs the pick and declares no rollback capability.
    """
    resolved = resolve(pick)
    return resolved is not None and not resolved[0].capabilities & ROLLBACK_CAPABILITIES


def is_host_cli_model(pick: str | None) -> bool:
    """Tell whether a composer pick names a model on a host CLI provider.

    Args:
        pick: The composer's model pick.

    Returns:
        Whether a registered provider runs the pick.
    """
    return resolve(pick) is not None


async def _rows(provider: ProviderFactory) -> list[dict[str, Any]]:
    """List one provider's models as menu rows, or none when its CLI is missing or fails.

    Args:
        provider: The provider.

    Returns:
        ``{value, label, provider, provider_label, reasoning_efforts, capabilities}`` rows;
        ``capabilities`` is the provider's sorted feature list, so the UI hides the rest.
    """
    try:
        if not await asyncio.to_thread(provider.available):
            return []
        models = await asyncio.wait_for(provider.list_models(), _LIST_TIMEOUT_SECONDS)
    except Exception:
        logger.warning("The %s model list failed", provider.provider_id, exc_info=True)
        return []
    capabilities = sorted(provider.capabilities)
    return [
        {
            "value": f"{provider.provider_id}/{model.id}",
            "label": model.label,
            "provider": provider.provider_id,
            "provider_label": provider.label,
            # The provider contract names no effort levels; each CLI uses its own default.
            "reasoning_efforts": [],
            "capabilities": capabilities,
        }
        for model in models
    ]


async def host_cli_models() -> list[dict[str, Any]]:
    """List the models of every installed provider, grouped by provider in registry order.

    Returns:
        The rows of each provider in turn.
    """
    for provider in await acp_registry.refresh_providers():
        PROVIDERS.setdefault(provider.provider_id, provider)
    groups = await asyncio.gather(*(_rows(provider) for provider in PROVIDERS.values()))
    return [row for group in groups for row in group]
