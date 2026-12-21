"""List the models of the Mac app composer's Local menu for the chat agent.

The composer's Local menu (``localMenuModels`` in
``frontend/src/features/local-runtime/lib/local-models.ts``) shows three
sources: the host CLIs, the keys saved on this Mac, and Managed (the linked
account's OpenRouter models on Skynet credits). The chat agent's model tools
read the same sources here, at call time, so they never answer from the
server catalogue, which is empty on a Mac.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from typing import Any, Literal

from ..billing import ProviderKeyVault
from ..local import hosted_link
from ..local.chat_providers import registry
from .model_catalog import CatalogModel, get_byok_catalog_cached
from .routers.billing import byok_catalog_for_user

MenuSource = Literal["cli", "key", "managed"]

_OPENROUTER = "openrouter"
# The same id shape as ``_OPENROUTER_MODEL_ID`` in model_router and ``isOpenRouterModelId`` in the frontend.
_OPENROUTER_MODEL_ID = re.compile(r"openrouter/[^/\s]+/[^/\s]+")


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


def _unique(rows: Iterable[tuple[CatalogModel, MenuSource]]) -> list[tuple[CatalogModel, MenuSource]]:
    """Keep the first row of each model id, as the composer menu does.

    Args:
        rows: The rows with their sources, in menu order.

    Returns:
        The rows, each id once.
    """
    seen: set[str] = set()
    kept: list[tuple[CatalogModel, MenuSource]] = []
    for row, source in rows:
        if row.value not in seen:
            seen.add(row.value)
            kept.append((row, source))
    return kept


def key_and_managed_models(engine: Any, username: str) -> list[tuple[CatalogModel, MenuSource]]:
    """List the menu's saved-key and Managed models, which a Skynet model call can run.

    Args:
        engine: The local database engine.
        username: The signed-in local user, who owns the keys and the account link.

    Returns:
        The saved keys' models (an OpenRouter key's rows under their keyed id),
        then the OpenRouter models on Skynet credits when an account is linked.
    """
    keyed: list[tuple[CatalogModel, MenuSource]] = [
        (_keyed(row), "key") for row in byok_catalog_for_user(ProviderKeyVault(engine=engine), username).models
    ]
    managed: list[tuple[CatalogModel, MenuSource]] = []
    if hosted_link.link_status(engine, username) is not None:
        # The linked account serves OpenRouter ids only (route_local_byok_model).
        managed = [(row, "managed") for row in get_byok_catalog_cached().models if row.provider == _OPENROUTER]
    return _unique([*keyed, *managed])


async def local_menu_models(engine: Any, username: str) -> list[tuple[CatalogModel, MenuSource]]:
    """List every model of the composer's Local menu, read now.

    Args:
        engine: The local database engine.
        username: The signed-in local user.

    Returns:
        The host CLI models, then the saved-key and Managed models, each id once.
    """
    cli: list[tuple[CatalogModel, MenuSource]] = [
        (
            CatalogModel(
                value=row["value"],
                label=row["label"],
                provider=row["provider"],
                supports_thinking=bool(row["reasoning_efforts"]),
                reasoning_efforts=list(row["reasoning_efforts"]),
                available=True,
            ),
            "cli",
        )
        for row in await registry.host_cli_models()
    ]
    rest = await asyncio.to_thread(key_and_managed_models, engine, username)
    return _unique([*cli, *rest])
