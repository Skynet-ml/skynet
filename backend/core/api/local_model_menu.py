"""List the Mac app composer's Local menu models that a chat subagent can run.

The composer's Local menu (``localMenuModels`` in
``frontend/src/features/local-runtime/lib/local-models.ts``) shows three
sources: the host CLIs, the keys saved on this Mac, and Managed (the linked
account's OpenRouter models on Skynet credits). A chat subagent can run on
each of them: on a host CLI as a child CLI turn, on the others as a Skynet
model call. Its catalogue reads all three sources again at each subagent
call, so it always matches the menu (SKY-1373). A turn's start only reads
the host CLI rows of the last listing: a listing can start each CLI and take
many seconds, and the turn must not wait for it. Before the first listing,
a turn's start lists the CLIs in the background for the next turns.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import litellm

from ..billing import ProviderKeyVault
from ..local import hosted_link
from ..local.chat_providers import registry
from .errors import DomainError
from .model_catalog import CatalogModel, listed_sees_images
from .routers.billing import byok_catalog_for_user

logger = logging.getLogger(__name__)

_OPENROUTER = "openrouter"
# The last full listing can miss a tagged model of these: some CLIs list by account, and Antigravity lists only
# when the user picks it.
_LISTED_APART = (*sorted(registry.BY_ACCOUNT), "antigravity")
# The same id shape as ``_OPENROUTER_MODEL_ID`` in model_router and ``isOpenRouterModelId`` in the frontend.
_OPENROUTER_MODEL_ID = re.compile(r"openrouter/[^/\s]+/[^/\s]+")
# ``isOpenRouterModelId`` in local-models.ts, which picks the Managed rows: a prefix match, as there.
_MANAGED_MODEL_ID = re.compile(r"openrouter/[^/]+/[^/]")
# The host CLI rows of the last fresh listing, or ``None`` before the first one. The CLIs are this
# Mac's, the same for every local user.
_last_cli_rows: list[dict[str, Any]] | None = None
# The background first listing. The reference keeps the task from garbage collection, and lets
# only one run at a time.
_cli_warmup: asyncio.Task[list[dict[str, Any]]] | None = None
# Whether each saved-key and Managed model of the last menu sees images, by plain id. The catalog of the
# Mac app is empty, because it has no platform key. Each menu read replaces the whole map. ``None`` is unknown.
_vision: dict[str, bool | None] = {}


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


def row_sees_images(row: CatalogModel) -> bool | None:
    """Tell whether a model row sees images, from memory only.

    The row's own flag is ``False`` also when LiteLLM says nothing, and a wrong "no" refuses a good message.

    Args:
        row: A row of the menu or the catalog, but not one of a key with an own endpoint.

    Returns:
        The answer, or ``None`` when no source declares it.
    """
    model = row.value.removeprefix(f"{_OPENROUTER}::")
    listed = listed_sees_images(model)
    if listed is not None:
        return listed
    if row.supports_vision:
        return True
    # LiteLLM names some models without their provider, and the catalog adds it.
    meta = litellm.model_cost.get(model, litellm.model_cost.get(model.partition("/")[2]))
    if meta is None:
        # Only a live listing has this model, and it declared the flag.
        return False
    if "image" in (meta.get("supported_modalities") or []):
        return True
    return None if meta.get("supports_vision") is None else False


def menu_sees_images(model: str) -> bool | None:
    """Tell whether a model of the last menu read sees images, from memory only.

    Args:
        model: The plain model id, without the name of a key in front.

    Returns:
        The answer, or ``None`` when it is unknown: no source declares it, that menu did not list the model, or only
        a key with an own endpoint did.
    """
    return _vision.get(model)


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
    global _vision
    own = byok_catalog_for_user(ProviderKeyVault(engine=engine), username).models
    managed = _managed_models(engine, username) if hosted_link.link_status(engine, username) is not None else []
    vision: dict[str, bool | None] = {}
    for row in [*own, *managed]:
        # An own endpoint's row names its key, and that endpoint does not declare images. When two rows of one
        # model differ, "sees images" wins, then "unknown", because a wrong "no" refuses a good message.
        if "::" not in row.value:
            answers = (row_sees_images(row), vision.get(row.value, False))
            vision[row.value] = True if True in answers else None if None in answers else False
    _vision = vision
    return _unique([*(_keyed(row) for row in own), *managed])


def _host_cli_row(row: dict[str, Any]) -> CatalogModel:
    """Turn one host CLI model row into a catalogue row, as ``hostCliCatalog`` in the frontend does.

    Args:
        row: One row of :func:`registry.host_cli_models`.

    Returns:
        The catalogue row. A CLI that lists its capabilities without ``effort`` takes no effort level.
    """
    capabilities = row.get("capabilities")
    efforts = list(row.get("reasoning_efforts") or [])
    if isinstance(capabilities, list) and "effort" not in capabilities:
        efforts = []
    return CatalogModel(
        value=row["value"],
        label=row.get("label") or row["value"],
        provider=row.get("provider") or "",
        supports_thinking=bool(efforts),
        reasoning_efforts=efforts,
        available=True,
    )


async def _list_host_clis(accounts: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """List the host CLIs' models and keep the default accounts' rows for the next turn starts.

    Args:
        accounts: The chat's account of each CLI in ``registry.BY_ACCOUNT``. A CLI without one gets its default.

    Returns:
        The rows.
    """
    global _last_cli_rows
    rows = await registry.host_cli_models(accounts)
    if await registry.are_default(accounts or {}):
        _last_cli_rows = rows
    return rows


def _log_warmup_failure(task: asyncio.Task[list[dict[str, Any]]]) -> None:
    """Log a failed background listing; the cache then stays as it was.

    Args:
        task: The finished background listing.
    """
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.warning("Could not list the host CLIs' models in the background", exc_info=error)


def _warm_cli_rows() -> None:
    """Start one background listing when no listing filled the host CLI rows yet."""
    global _cli_warmup
    if _last_cli_rows is None and (_cli_warmup is None or _cli_warmup.done()):
        _cli_warmup = asyncio.create_task(_list_host_clis())
        _cli_warmup.add_done_callback(_log_warmup_failure)


async def local_menu_models(
    engine: Any,
    username: str,
    *,
    fresh_cli: bool = True,
    accounts: Mapping[str, str] | None = None,
    tagged: Sequence[str] = (),
) -> list[CatalogModel]:
    """List the composer's Local menu models, in menu order: host CLIs, saved keys, then Managed.

    Args:
        engine: The local database engine.
        username: The signed-in local user, who owns the keys and the account link.
        fresh_cli: Whether to list the host CLIs again; else use the rows of the last listing,
            or none before the first one, which then starts in the background.
        accounts: The chat's account of each CLI in ``registry.BY_ACCOUNT``. A CLI without one gets its default.
        tagged: The models that the user tagged. Without ``fresh_cli``, a tagged model that the last
            listing misses reads only its own CLI's rows.

    Returns:
        The menu's rows, each id once.
    """
    if fresh_cli:
        rows = await _list_host_clis(accounts)
    else:
        _warm_cli_rows()
        rows = await registry.known_rows(_last_cli_rows or [], accounts or {})
        listed = {row["value"] for row in rows} if tagged else set()
        missed = {tag.partition("/")[0] for tag in tagged if tag not in listed}
        for provider in _LISTED_APART:
            if provider in missed:
                own = await registry.tagged_rows(provider, accounts or {})
                rows = [*(row for row in rows if row["provider"] != provider), *own]
    cli = [_host_cli_row(row) for row in rows]
    rest = await asyncio.to_thread(key_and_managed_models, engine, username)
    return _unique([*cli, *rest])
