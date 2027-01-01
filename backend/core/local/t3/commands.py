"""The slash commands and skills that the chat engine knows for a CLI account."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import PurePath
from typing import Any

from ..cli_commands import clean
from .accounts import engine_account
from .client import T3EngineError
from .engine import get_engine


async def engine_commands(
    provider_id: str, account_id: str, folder: PurePath | None
) -> tuple[list[dict[str, Any]], bool] | None:
    """Ask the engine for the commands of a CLI in a folder.

    Args:
        provider_id: Skynet's provider id.
        account_id: Skynet's account id.
        folder: The chat's folder, which the user picked in the app, or ``None``.

    Returns:
        ``{name, description, hint, aliases}`` rows, and whether more can come soon. ``None`` when the engine
        is not ready or does not have the account.
    """
    try:
        args = [engine_account(provider_id, account_id), *([str(folder)] if folder else [])]
        found = await get_engine().client().call("slashCommands", "list", *args)
    except (T3EngineError, ValueError):
        return None
    rows = [{**asdict(command), "aliases": list(command.aliases)} for command in clean(found["commands"])]
    return rows, found["more"]


async def engine_skills(provider_id: str, account_id: str, folder: str | None) -> list[dict[str, str]] | None:
    """Ask the engine for the skills of a CLI in a folder.

    Args:
        provider_id: Skynet's provider id.
        account_id: Skynet's account id.
        folder: The chat's folder, which the user picked in the app, or ``None``.

    Returns:
        ``{name, description}`` rows without the skills that the user switched off. ``None`` when the engine is
        not ready or does not have the account.
    """
    try:
        args = [engine_account(provider_id, account_id), *([folder] if folder else [])]
        found = await get_engine().client().call("skills", "list", *args)
    except (T3EngineError, ValueError):
        return None
    return [{"name": skill["name"], "description": skill["description"]} for skill in found]
