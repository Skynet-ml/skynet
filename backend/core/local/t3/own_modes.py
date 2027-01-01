"""The own permission mode of each chat that runs a turn with another mode while nobody watches.

T3 keeps one mode for a chat and has none for one turn. So Skynet changes the mode of the chat for such a turn, and
gives the chat its own mode back after it. The file keeps that debt until it is paid, also when the app or the engine
ends first.
"""

import asyncio
import json
import logging
from pathlib import Path
from uuid import uuid4
from weakref import WeakValueDictionary

from ...config import settings
from ...safe_paths import replace_file
from .client import T3Client, T3EngineError, T3RefusedError

logger = logging.getLogger(__name__)

MODES_FILE = "own-permission-modes.json"
# The engine's permission modes. The first one allows the least.
_STRICTEST_FIRST = ("approval-required", "auto-accept-edits", "auto", "full-access")
_BUSY = (
    "A turn that Skynet started works in this chat with another permission mode. "
    "Stop it or wait until it ends, then send the message again."
)
_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
# Holds the tasks, because the loop itself keeps only a weak reference.
_tasks: set[asyncio.Task[bool]] = set()


def lock(chat_id: str) -> asyncio.Lock:
    """Return the lock of a chat. Who changes the mode or sends a message holds it.

    Args:
        chat_id: The chat.

    Returns:
        The lock.
    """
    return _locks.setdefault(chat_id, asyncio.Lock())


def _read() -> dict[str, dict[str, str]]:
    """Read the chats that wait for their own mode.

    Returns:
        ``own``, ``given`` and ``message_id`` of each chat; empty when there is no file.
    """
    try:
        stored = json.loads((Path(settings.local_state_dir) / MODES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _write(entries: dict[str, dict[str, str]]) -> None:
    """Store the chats that wait for their own mode.

    Args:
        entries: The entry of each chat.
    """
    path = Path(settings.local_state_dir) / MODES_FILE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    draft = path.with_name(f".{MODES_FILE}.{uuid4().hex}")
    try:
        draft.write_text(json.dumps(entries), encoding="utf-8")
        replace_file(draft, path)
    finally:
        draft.unlink(missing_ok=True)


def remember(chat_id: str, own: str, given: str, message_id: str) -> None:
    """Store the own mode of a chat. Call it before the mode changes.

    Args:
        chat_id: The chat.
        own: The chat's own mode.
        given: The mode of the turn.
        message_id: The message of the turn.

    Raises:
        T3RefusedError: The mode cannot be stored, so it must not change.
    """
    try:
        if not settings.local_state_dir:
            raise OSError("no folder for the local state")
        _write({**_read(), chat_id: {"own": own, "given": given, "message_id": message_id}})
    except OSError as error:
        raise T3RefusedError("refused", "The permission mode of this chat cannot be stored.") from error


def _forget(chat_id: str) -> None:
    """Drop the entry of a chat.

    Args:
        chat_id: The chat.
    """
    _write({key: entry for key, entry in _read().items() if key != chat_id})


async def _pay(client: T3Client, chat_id: str) -> bool:
    """Give a chat its own mode back. The caller holds the lock of the chat.

    Args:
        client: The engine's client.
        chat_id: The chat.

    Returns:
        False when the engine did not take it. The entry stays then.
    """
    entry = _read().get(chat_id)
    if entry is None:
        return True
    try:
        chat = next((row for row in await client.call("threads", "list") if row["id"] == chat_id), None)
        # Another mode is a later choice of the user, and stays. A cancelled start can leave a change on its way
        # while the chat still shows its own mode, so this sends the own mode then also.
        if chat is not None and chat["permissionMode"] in (entry["own"], entry["given"]):
            await client.call("turns", "setPermissionMode", chat_id, entry["own"])
        _forget(chat_id)
    except (T3EngineError, OSError) as error:
        logger.warning("A chat did not get its own permission mode back: %s", type(error).__name__)
        return False
    return True


async def _give_back(client: T3Client, chat_id: str, message_id: str | None) -> bool:
    """Take the lock of a chat and give it its own mode back.

    Args:
        client: The engine's client.
        chat_id: The chat.
        message_id: The message of the turn that ended, or ``None`` for each turn.

    Returns:
        False when the engine did not take it.
    """
    async with lock(chat_id):
        if message_id is not None and _read().get(chat_id, {}).get("message_id") != message_id:
            return True
        return await _pay(client, chat_id)


async def give_back(client: T3Client, chat_id: str, message_id: str | None = None) -> bool:
    """Give a chat its own mode back. A cancelled caller does not stop it.

    Args:
        client: The engine's client.
        chat_id: The chat.
        message_id: The message of the turn that ended. A newer turn of the chat keeps its mode. ``None`` for each.

    Returns:
        False when the engine did not take it. The next turn and the next start of the engine try again.
    """
    task = asyncio.create_task(_give_back(client, chat_id, message_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return await asyncio.shield(task)


async def before_user(client: T3Client, chat_id: str) -> None:
    """Make sure that what the user starts now does not run with the mode of an unwatched turn.

    Args:
        client: The engine's client.
        chat_id: The chat.

    Raises:
        T3RefusedError: The chat still has that mode. Most CLIs cannot change it while a turn works.
    """
    if not await give_back(client, chat_id):
        raise T3RefusedError("refused", _BUSY)


async def settle(client: T3Client, chat_id: str, asked: str | None) -> str | None:
    """Do the same for a message, and choose its mode. The caller holds the lock of the chat.

    Args:
        client: The engine's client.
        chat_id: The chat.
        asked: The mode of the message, or ``None`` for the chat's own.

    Returns:
        The mode for the message. A composer that still shows the mode of the unwatched turn does not choose it, so
        the stricter one of the two modes wins then.

    Raises:
        T3RefusedError: The chat still has that mode.
    """
    entry = _read().get(chat_id)
    if entry is None:
        return asked
    if not await _pay(client, chat_id):
        raise T3RefusedError("refused", _BUSY)
    if asked != entry["given"]:
        return asked
    return min(entry["own"], entry["given"], key=_STRICTEST_FIRST.index)


def copied(chat_id: str, new_chat_id: str) -> None:
    """Store that a copy of a chat gets the chat's own mode. Call it before the copy.

    Args:
        chat_id: The chat.
        new_chat_id: The copy.

    Raises:
        T3RefusedError: The mode cannot be stored.
    """
    entry = _read().get(chat_id)
    if entry is not None:
        remember(new_chat_id, entry["own"], entry["given"], "")


async def sync(client: T3Client) -> None:
    """Give each chat its own mode back after a start of the engine.

    Args:
        client: The client of the engine.
    """
    for chat_id in _read():
        await give_back(client, chat_id)
