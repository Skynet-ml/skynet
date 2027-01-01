"""The CLIs and their models for the screens. An engine in WSL tells them, because it runs the CLIs of Linux."""

from __future__ import annotations

from typing import Any

from .. import wsl_engine
from ..chat_providers import registry
from ..chat_providers.base import ChatMode
from .accounts import engine_account
from .client import T3EngineError
from .engine import get_engine


async def _engine_clis() -> dict[str, dict[str, Any]]:
    """Read the CLIs of the engine.

    Returns:
        The rows of the engine by its account id.

    Raises:
        T3EngineError: The engine does not answer.
    """
    return {row["account"]: row for row in await get_engine().client().call("models", "listClis")}


def _engine_cli(provider_id: str, clis: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Return the engine's row of a CLI's first account when the CLI is installed.

    Args:
        provider_id: Skynet's provider id.
        clis: The rows of :func:`_engine_clis`.

    Returns:
        The row, or ``None`` when the CLI is not installed or the engine does not have it.
    """
    try:
        row = clis.get(engine_account(provider_id))
    except ValueError:
        return None
    return row if row and row["installed"] else None


async def provider_list(*, after_change: bool = False) -> list[dict[str, Any]]:
    """List the providers, with the install state of the computer that runs the chats.

    Args:
        after_change: Whether a change is already saved. Its answer must not fail because the engine does.

    Returns:
        The entries of :func:`registry.provider_list`. In WSL ``installed`` comes from the engine.

    Raises:
        T3EngineError: The engine in WSL does not answer, so nobody knows which CLIs are there.
    """
    entries = await registry.provider_list()
    if not wsl_engine.is_on():
        return entries
    try:
        clis = await _engine_clis()
    except T3EngineError:
        if not after_change:
            raise
        clis = {}
    return [{**entry, "installed": _engine_cli(entry["id"], clis) is not None} for entry in entries]


async def wsl_models(provider_id: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """List the models of the CLIs in WSL and start no CLI of Windows.

    Args:
        provider_id: The only provider to list, or ``None`` for all.

    Returns:
        The rows and the signed-out CLIs, as :func:`registry.host_cli_listing` gives them. The screen takes the
        efforts and options from the engine itself.

    Raises:
        T3EngineError: The engine does not answer.
    """
    clis = await _engine_clis()
    accounts = {row["account"]: row for row in await get_engine().client().call("providers", "list")}
    rows: list[dict[str, Any]] = []
    signed_out: list[dict[str, str]] = []
    for entry in await registry.provider_list():
        cli = _engine_cli(entry["id"], clis) if provider_id in (None, entry["id"]) and entry["enabled"] else None
        if cli is None:
            continue
        label = entry["label"] or entry["name"]
        if accounts.get(cli["account"], {}).get("signIn") == "signed_out":
            signed_out.append({"provider": entry["id"], "provider_label": label})
        rows += [
            {
                "value": f"{entry['id']}/{model['id']}",
                "label": model["name"],
                "provider": entry["id"],
                "provider_label": label,
                "reasoning_efforts": [],
                "capabilities": sorted(registry.PROVIDERS[entry["id"]].capabilities),
                "modes": [mode.value for mode in ChatMode],
                "options": [],
            }
            for model in cli["models"]
        ]
    return rows, signed_out
