"""List the Mac app composer's Local menu models that a chat subagent can run.

The composer's Local menu (``localMenuModels`` in
``frontend/src/features/local-runtime/lib/local-models.ts``) shows three
sources: the host CLIs, the keys saved on this Mac, and Managed (the linked
account's OpenRouter models on Skynet credits). A subagent runs on a Skynet
model call, so its catalogue reads the saved keys and Managed here, at turn
start; a host CLI cannot run a subagent.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import Any

from ..billing import ProviderKeyVault
from ..local import hosted_link
from .errors import DomainError
from .model_catalog import CatalogModel
from .routers.billing import byok_catalog_for_user

logger = logging.getLogger(__name__)

_OPENROUTER = "openrouter"
# The same id shape as ``_OPENROUTER_MODEL_ID`` in model_router and ``isOpenRouterModelId`` in the frontend.
_OPENROUTER_MODEL_ID = re.compile(r"openrouter/[^/\s]+/[^/\s]+")
# ``isOpenRouterModelId`` in local-models.ts, which picks the Managed rows: a prefix match, as there.
_MANAGED_MODEL_ID = re.compile(r"openrouter/[^/]+/[^/]")


def _keyed(row: CatalogModel) -> CatalogModel:
    """Give a saved OpenRouter key's row the keyed id that the composer sends.

    Managed lists the same OpenRouter ids, so the key's row is
    ``openrouter::<id>``: the router runs a keyed pick on the key and a plain
    one on Skynet credits (SKY-1361).

    Args:
        row: One row of the saved keys' catalogue.

    Returns:
        The row, with the keyed id for an OpenRouter key's model.
    """
    if row.byok_provider == _OPENROUTER and _OPENROUTER_MODEL_ID.fullmatch(row.value):
        return row.model_copy(update={"value": f"{_OPENROUTER}::{row.value}"})
    return row


def _unique(rows: Iterable[CatalogModel]) -> list[CatalogModel]:
    """Keep the first row of each model id, as the composer menu does.

    Args:
        rows: The rows, in menu order.

    Returns:
        The rows, each id once.
    """
    seen: set[str] = set()
    kept: list[CatalogModel] = []
    for row in rows:
        if row.value not in seen:
            seen.add(row.value)
            kept.append(row)
    return kept


def _managed_models(engine: Any, username: str) -> list[CatalogModel]:
    """List the linked account's Managed models, as the composer menu shows them.

    The composer reads the hosted ``/models`` catalogue and keeps the
    available rows with no ``byok_provider`` and an OpenRouter id
    (``localMenuModels`` and ``webMenuModels`` with ``openRouterOnly``). The
    linked account serves OpenRouter ids only (route_local_byok_model), so a
    host CLI id that the composer also keeps there is left out.

    Args:
        engine: The local database engine.
        username: The signed-in local user, who owns the account link.

    Returns:
        The Managed rows, or none when hosted does not answer with a catalogue.
    """
    try:
        body = hosted_link.hosted_get(engine, username, "/models")
    except DomainError:
        # The composer shows no Managed group then either; the keys still serve subagents.
        logger.warning("Could not read the linked account's models; subagents get no Managed model", exc_info=True)
        return []
    rows = body.get("models")
    managed: list[CatalogModel] = []
    for item in rows if isinstance(rows, list) else []:
        try:
            row = CatalogModel.model_validate(item)
        except ValueError:
            continue
        if row.available and not row.byok_provider and _MANAGED_MODEL_ID.match(row.value):
            managed.append(row)
    return managed


def key_and_managed_models(engine: Any, username: str) -> list[CatalogModel]:
    """List the menu's saved-key and Managed models, which a Skynet model call can run.

    It calls hosted, so run it off the event loop.

    Args:
        engine: The local database engine.
        username: The signed-in local user, who owns the keys and the account link.

    Returns:
        The saved keys' models (an OpenRouter key's rows under their keyed id),
        then the linked account's Managed models, each id once.
    """
    keyed = [_keyed(row) for row in byok_catalog_for_user(ProviderKeyVault(engine=engine), username).models]
    managed = _managed_models(engine, username) if hosted_link.link_status(engine, username) is not None else []
    return _unique([*keyed, *managed])
