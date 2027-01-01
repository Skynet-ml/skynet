"""The user's MCP servers that one chat of the engine can turn on or off.

The engine keeps the switches of a chat and of a folder, and Skynet has the servers. The switches count when Skynet
builds the chat's tools (:mod:`.tools`), so a change starts with the next message.
"""

import asyncio
from pathlib import Path
from typing import Any

from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.mcp_connector_tools import switchable_servers
from ..cli_accounts import AccountError, account_env
from .accounts import sync
from .client import T3EngineError, T3InvalidError, T3RefusedError
from .engine import get_engine
from .tools import _Backend
from .turns import _NO_TOOL_SERVER


async def chat_mcp_servers(
    username: str, *, chat_id: str | None, engine_id: str, permission_mode: str, folder: str
) -> dict[str, Any]:
    """Read the servers and the switches of a chat.

    Args:
        username: The chat's owner.
        chat_id: The chat, or ``None`` for a new one.
        engine_id: The engine's id of the account that the composer shows.
        permission_mode: The permission mode that the composer shows.
        folder: The chat's project folder, or an empty text for a chat without a project.

    Returns:
        ``servers`` with ``name`` and ``on`` (the switch of the settings), and the switches ``chat`` and ``folder``.

    Raises:
        T3EngineError: The engine does not answer, the account does not exist, or its CLI takes no MCP server.
    """
    client = get_engine().client()
    try:
        accounts = await sync(client)
    except AccountError as error:
        raise T3RefusedError("refused", "The CLI accounts cannot be read.") from error
    account = next((entry for entry in accounts if entry.engine_id == engine_id), None)
    if account is None:
        raise T3InvalidError("invalid", "This chat has no account of a CLI.")
    if account.provider_id in _NO_TOOL_SERVER:
        raise T3EngineError("unsupported", "Skynet gives this CLI no MCP server.")
    chat = None
    if chat_id is not None:
        chat = next((row for row in await client.call("threads", "list") if row["id"] == chat_id), None)
    wanted = {"chatId": chat_id} if chat else {}
    scope = await client.call("mcpScope", "get", {**wanted, **({"folder": folder} if folder else {})})
    place = str((chat or {}).get("worktreePath") or folder)

    def read() -> dict[str, bool]:
        """Read the Mac's list for this chat.

        Returns:
            Whether each server is on in the settings, by name.
        """
        try:
            env = account_env(account.provider_id, account.account_id, local_workspace(chat_id) if chat_id else None)
        except AccountError:
            # The CLI itself tells the user. The tools of the chat are built the same way.
            env = {}
        return switchable_servers(
            _Backend.engine,
            username,
            cli=(account.provider_id, env),
            project=Path(place) if place else None,
            engine_mode=permission_mode,
        )

    servers = await asyncio.to_thread(read)
    return {"servers": [{"name": name, "on": on} for name, on in sorted(servers.items())], **scope}
