"""The favorites, hidden models and model order of each CLI, which the chat engine keeps.

Skynet's settings file has a copy for the time that the engine is off. A change goes to the file first and is
marked as not sent, so a change that the user made while the engine was off reaches the engine later.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from .. import cli_accounts, cli_settings
from .accounts import engine_account
from .client import T3Client, T3EngineError

# The engine's name of each list.
_NAMES = {"favoriteModels": "favorites", "hiddenModels": "hidden", "modelOrder": "order"}
# One sync at a time: an older one must not overwrite the lists of a newer one.
_lock = asyncio.Lock()


def _engine_accounts(provider_id: str) -> list[str]:
    """Return the engine's ids of a CLI's accounts. Skynet has one set of lists for all of them.

    Args:
        provider_id: Skynet's provider id.

    Returns:
        The ids, the CLI's first account first. None for a CLI that the engine does not have, and while the account
        list does not read.
    """
    try:
        return [engine_account(provider_id, account.id) for account in cli_accounts.accounts(provider_id)]
    except (ValueError, cli_accounts.AccountError):
        return []


def _saved_lists() -> list[dict[str, Any]]:
    """Read the lists of the settings file for the first copy to the engine.

    Returns:
        ``{account, favorites, hidden, order}`` of each account whose CLI has a list.
    """
    rows = []
    for provider_id in cli_settings.saved_providers():
        values = cli_settings.settings_for(provider_id).values
        lists = {name: values.get(key) or [] for key, name in _NAMES.items()}
        if any(lists.values()):
            rows += [{"account": account, **lists} for account in _engine_accounts(provider_id)]
    return rows


async def sync(client: T3Client) -> dict[str, Any]:
    """Send the lists that the engine does not have yet.

    The first copy never replaces a list that the engine already has.

    Args:
        client: The client of the engine that runs now.

    Returns:
        The engine's lists: ``{favorites: [{account, model}] | None, accounts: [{account, hidden, order}] | None}``.

    Raises:
        T3EngineError: When the engine does not answer. What it did not get stays marked.
    """
    async with _lock:
        lists = await client.call("models", "lists")
        if None in (lists["favorites"], lists["accounts"]) and (saved := await asyncio.to_thread(_saved_lists)):
            await client.call("models", "copyLists", saved)
            lists = await client.call("models", "lists")
        unsent = await asyncio.to_thread(cli_settings.unsent_lists)
        for provider_id, values in unsent.items():
            accounts = await asyncio.to_thread(_engine_accounts, provider_id)
            if not accounts:
                continue
            changed = {_NAMES[key]: models for key, models in values.items()}
            for account in accounts:
                await client.call("models", "setLists", account, changed)
            await asyncio.to_thread(cli_settings.mark_lists_sent, provider_id, values)
        return await client.call("models", "lists") if unsent else lists


async def engine_lists(provider_id: str, client_of: Callable[[], T3Client]) -> dict[str, list[str]] | None:
    """Read the lists of one CLI from the engine, after the changes that it does not have yet.

    Args:
        provider_id: Skynet's provider id.
        client_of: Gives the client of the engine that runs now, or raises ``T3EngineError``.

    Returns:
        The model ids by field key, or ``None`` when the file counts: the engine is off or does not have the CLI.
    """
    accounts = await asyncio.to_thread(_engine_accounts, provider_id)
    if not accounts:
        return None
    try:
        lists = await sync(client_of())
    except T3EngineError:
        return None
    first = accounts[0]
    own = next((row for row in lists["accounts"] or [] if row["account"] == first), {"hidden": [], "order": []})
    return {
        "favoriteModels": [row["model"] for row in lists["favorites"] or [] if row["account"] == first],
        "hiddenModels": own["hidden"],
        "modelOrder": own["order"],
    }
