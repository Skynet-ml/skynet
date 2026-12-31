"""Open the worktree of a chat to Skynet's own folder checks.

The engine makes and picks the worktrees of its chats. The terminal and the local folder routes read only folders that
:mod:`core.local.picked_folders` knows, so a worktree must be recorded there first.
"""

from __future__ import annotations

import asyncio

from ...config import settings
from .. import worktrees
from ..picked_folders import record_worktree
from .client import T3EngineError
from .engine import get_engine

_SECONDS = 30.0


async def open_worktree(chat_id: str) -> str | None:
    """Find the worktree of an engine's chat, and record it when Git lists it for the chat's project.

    Args:
        chat_id: The chat.

    Returns:
        The worktree's path, also when it is not recorded: the caller still checks it with ``is_picked``. ``None`` for
        a chat in its project folder, a chat that the engine does not have, and an engine that does not answer.
    """
    try:
        chats = await get_engine().client().call("threads", "list")
    except T3EngineError:
        return None
    chat = next((row for row in chats if row["id"] == chat_id), None)
    if chat is None:
        return None
    path = chat["worktreePath"]
    if path and await asyncio.to_thread(worktrees.find_reusable, chat["folder"], path):
        await asyncio.to_thread(record_worktree, path, chat["folder"], settings.local_state_dir)
    return path


async def _folders() -> dict[str, str]:
    """Read where the engine's chats work.

    Returns:
        The worktree, else the project folder, of each chat by its id.
    """
    rows = await get_engine().client().call("threads", "list")
    return {row["id"]: row["worktreePath"] or row["folder"] for row in rows}


def chat_folders() -> dict[str, str] | None:
    """Read where the engine's chats work, for a caller in a worker thread. Blocking.

    Returns:
        The folder of each chat by its id, also of an archived chat. ``None`` when the engine does not answer.
    """
    loop = get_engine().loop
    if loop is None:
        return None
    answer = asyncio.run_coroutine_threadsafe(_folders(), loop)
    try:
        return answer.result(_SECONDS)
    except T3EngineError:
        return None
    except TimeoutError:
        answer.cancel()
        return None
