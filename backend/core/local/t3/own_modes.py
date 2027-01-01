"""The own permission mode of each chat that runs a turn with a stricter mode, for a schedule or an outside agent.

T3 keeps one mode for a chat and has none for one turn. A message can join a turn by a route that Skynet does not see:
T3's own queue, a phone or a linked computer. So such a turn never gets a looser mode than its chat, as in T3's own
scheduled tasks. For a stricter one Skynet changes the mode of the chat, and gives the chat its own mode back after the
turn. The file keeps that debt until it is paid, also when the app or the engine ends first. A message of an outside
agent obeys the same rule, and its mode is also never looser than the one that the user approved for the agent. An
older version of Skynet can have left a looser mode in it, so each message of the user still checks for one.

While the answer of a change is not known, the chat is in doubt: a phone can have picked a mode before or after the
change, and nobody can tell. The file says so before the change goes out. When the engine changed nothing, the entry of
before comes back. A chat that stays in doubt, after a lost answer or an end of the app, gets no message and soon the
strictest mode, and the user picks a looser one again. It is also not copied or moved.

A copy of a chat owes the same mode as the chat. When the answer of the copy is lost, the copy can show much later, so
a list without it does not pay the debt. The next message, pick or engine start does.

A chat that moves to another computer takes the mode that it has then, and Skynet cannot correct it there. The engine
begins no move by itself. Skynet tells it to, and only while the chat owes nothing and no change is open.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Coroutine
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4
from weakref import WeakSet, WeakValueDictionary

from ...config import settings
from ...safe_paths import replace_file
from .client import NOT_SENT, T3Client, T3DisconnectedError, T3EngineError, T3RefusedError

logger = logging.getLogger(__name__)
T = TypeVar("T")

MODES_FILE = "own-permission-modes.json"
# The statuses of a chat that does work now.
WORKING = frozenset({"starting", "running", "waiting", "queued"})
# The engine's permission modes. The first one allows the least.
_STRICTEST_FIRST = ("approval-required", "auto-accept-edits", "auto", "full-access")
# The ``given`` of a chat in doubt. Its ``own`` is the strictest mode.
_UNKNOWN = "unknown"
_BUSY = (
    "A turn that Skynet started works in this chat with another permission mode. "
    "Stop it or wait until it ends, then send the message again."
)
_CHANGED = "The chat works, or has another permission mode now. Try again."
_DAMAGED = (
    f"Skynet cannot read {MODES_FILE} in its data folder, so a chat can still have the permission mode of a turn that "
    "Skynet started. Check the permission modes of your chats, then delete this file."
)
_RETRY_SECONDS = 5.0
# How often Skynet looks at a move that waits.
_MOVE_SECONDS = 1.0
# How long a free chat waits for the repair of its mode before its move ends.
_HELD_SECONDS = 60.0
_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_mode_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
# Holds the tasks, because the loop itself keeps only a weak reference.
_tasks: set[asyncio.Task[Any]] = set()


class HeldModeError(T3RefusedError):
    """The chat still has the mode of an unwatched turn."""


class ChangedModeError(T3RefusedError):
    """The chat works, or has another mode than its caller saw."""


class UnknownChatError(T3RefusedError):
    """The engine does not show the chat. A copy whose answer was lost can show later."""


@dataclass(eq=False)
class TurnMode:
    """What a turn must know about the picks that the user makes while it starts, or while its mode has a limit."""

    chat_id: str
    message_id: str
    # Nobody watches the turn, or an outside agent sent it. A looser pick then waits for its end.
    limited: bool
    # The mode that the turn starts with, when it is known.
    given: str | None = None
    # The user picked a mode after the message, so the mode of the message is the older choice.
    repicked: bool = False
    # The engine shows the turn. Before that, its list can still show an idle chat.
    placed: bool = False
    over: bool = False

    def __post_init__(self) -> None:
        """Let :func:`pick` find the turn. The turn itself keeps this object alive."""
        _turns.add(self)


_turns: WeakSet[TurnMode] = WeakSet()


def stricter(first: str, second: str) -> str:
    """Choose the mode that allows less.

    Args:
        first: A permission mode of the engine.
        second: Another one.

    Returns:
        One of the two.
    """
    return min(first, second, key=_STRICTEST_FIRST.index)


def lock(chat_id: str) -> asyncio.Lock:
    """Return the lock of a chat. Who changes the mode or sends a message holds it.

    Args:
        chat_id: The chat.

    Returns:
        The lock.
    """
    return _locks.setdefault(chat_id, asyncio.Lock())


def changing(chat_id: str) -> asyncio.Lock:
    """Return the short lock around one change of a chat's mode, and around the send of a message.

    A pick of the user takes only this one, so it does not wait for the whole start of a turn. Who needs both locks
    takes :func:`lock` first.

    Args:
        chat_id: The chat.

    Returns:
        The lock. It serves its waiters in their order, so a pick before a send reaches the engine before it.
    """
    return _mode_locks.setdefault(chat_id, asyncio.Lock())


def owes(chat_id: str) -> bool:
    """Tell whether a chat waits for another mode than the one of its turn.

    Args:
        chat_id: The chat.

    Returns:
        The answer.

    Raises:
        T3RefusedError: The stored modes cannot be read.
    """
    entry = _read().get(chat_id)
    return entry is not None and entry["own"] != entry["given"]


def own(chat_id: str, now: str) -> str:
    """Find the mode that a chat gets after its turn. A pick of the user that waits for it must not get lost.

    Args:
        chat_id: The chat.
        now: The mode that the engine shows.

    Returns:
        The mode.

    Raises:
        T3RefusedError: The stored modes cannot be read.
    """
    entry = _read().get(chat_id)
    if entry is None or entry["own"] == entry["given"]:
        return now
    # Another mode than the one of the turn can be a pick on a phone or an old list. Nothing tells which one is newer.
    return entry["own"] if now == entry["given"] else stricter(entry["own"], now)


def _limited(chat_id: str) -> TurnMode | None:
    """Find a turn of a chat whose mode has a limit.

    Args:
        chat_id: The chat.

    Returns:
        One that the engine does not show yet, or the one with the strictest mode, or ``None``.
    """
    turns = [turn for turn in _turns if turn.chat_id == chat_id and not turn.over and turn.limited and turn.given]
    return min(turns, key=lambda turn: (turn.placed, _STRICTEST_FIRST.index(str(turn.given))), default=None)


async def pick(
    client: T3Client, chat_id: str, mode: str, only_this_chat: bool = False, *, expected: str | None = None
) -> None:
    """Set the mode that the user picked for a chat and its side chats.

    A turn with a limit never gets a looser mode by this. The chat gets such a mode after that turn. Each side chat
    has its own turns, so one that can take the mode gets it at once, also while the chat itself waits.

    Args:
        client: The engine's client.
        chat_id: The chat.
        mode: The mode.
        only_this_chat: Whether the side chats keep their modes.
        expected: The mode that an outside agent saw. The user's pick after that wins, and a turn keeps its mode.

    Raises:
        ChangedModeError: The chat works, or does not have the expected mode.
        T3EngineError: The engine does not take the mode, or it cannot be stored.
    """
    await _pick(client, chat_id, mode, expected)
    if not only_this_chat:
        await pick_for_side_chats(client, chat_id, mode)


async def pick_for_side_chats(client: T3Client, chat_id: str, mode: str) -> None:
    """Set the mode that the user picked for a chat in its side chats only.

    Args:
        client: The engine's client.
        chat_id: The chat.
        mode: The mode.

    Raises:
        T3EngineError: The engine does not take the mode, or it cannot be stored.
    """
    failed: T3EngineError | None = None
    for chat in await client.call("threads", "list"):
        if chat.get("sideChat") and chat["parentId"] == chat_id and not chat.get("archived"):
            try:
                await _pick(client, chat["id"], mode)
            except T3EngineError as error:
                # The other side chats must still get a stricter mode.
                failed = failed or error
    if failed is not None:
        raise failed


async def _pick(client: T3Client, chat_id: str, mode: str, expected: str | None = None) -> None:
    """Do it for one chat.

    Args:
        client: The engine's client.
        chat_id: The chat.
        mode: The mode.
        expected: The mode that the chat must have now, without any work.

    Raises:
        ChangedModeError: The chat works, or does not have the expected mode.
        T3EngineError: The engine does not take the mode, or it cannot be stored.
    """
    async with changing(chat_id):
        entry = _read().get(chat_id)
        if expected is not None:
            seen = await _chat(client, chat_id)
            starts = any(turn.chat_id == chat_id and not turn.over and not turn.placed for turn in _turns)
            idle = seen is not None and seen["status"] not in WORKING and not starts and not owes(chat_id)
            if seen is None or not idle or seen["permissionMode"] != expected:
                raise ChangedModeError("refused", _CHANGED)
        limited = _limited(chat_id)
        chat = await _chat(client, chat_id) if entry is not None or limited is not None else None
        works = chat is not None and ((limited is not None and not limited.placed) or chat["status"] in WORKING)
        waits = False
        after = entry if works else None
        if works and mode in _STRICTEST_FIRST:
            now = chat["permissionMode"]
            message_id = entry["message_id"] if entry is not None else limited.message_id if limited else ""
            waits = now != mode and stricter(now, mode) == now
            after = {"own": mode, "given": now if waits else mode, "message_id": message_id}
        if waits:
            _store(chat_id, after)
        # Without an expected mode this is the newest pick of the user, so it replaces each other mode.
        elif await _change(client, chat_id, mode, expected, entry, after) != mode:
            raise ChangedModeError("refused", _CHANGED)
        for turn in _turns:
            if turn.chat_id == chat_id and not turn.over:
                turn.repicked = True
                if turn.limited and turn.given and mode in _STRICTEST_FIRST:
                    turn.given = stricter(turn.given, mode)


def _read() -> dict[str, dict[str, str]]:
    """Read the chats that wait for their own mode.

    Returns:
        ``own``, ``given`` and ``message_id`` of each chat; empty when there is no file.

    Raises:
        T3RefusedError: The file is damaged. An empty answer would let a message run with the mode of another turn.
    """
    try:
        stored = json.loads((Path(settings.local_state_dir) / MODES_FILE).read_text(encoding="utf-8"))
        if any(entry.keys() != {"own", "given", "message_id"} for entry in stored.values()):
            raise ValueError("another form")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AttributeError) as error:
        raise T3RefusedError("refused", _DAMAGED) from error
    return stored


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


async def _pay(client: T3Client, chat_id: str, entry: dict[str, str]) -> str | None:
    """Give a chat its own mode back, or the strictest one when it is in doubt. The caller holds the chat's lock.

    Args:
        client: The engine's client.
        chat_id: The chat.
        entry: The stored modes of the chat, or those of a turn without a ``message_id``.

    Returns:
        The mode that the chat has now, when a phone set it at the same time or the chat was in doubt. Else ``None``.

    Raises:
        HeldModeError: The turn still works, so its mode must not change. The entry stays.
        UnknownChatError: The engine does not show the chat. The entry stays.
        T3EngineError: The engine did not take it. The entry stays.
        OSError: The entry stays, because the file cannot be written.
    """
    async with changing(chat_id):
        # The user can pick another mode until here.
        stored = _read().get(chat_id)
        if stored is None and "message_id" in entry:
            return None
        entry = stored or entry
        chat = await _chat(client, chat_id)
        limited = _limited(chat_id)
        # The turn keeps the mode that it started with, whatever mode the chat shows now. The list can still show an
        # idle chat when the turn starts.
        if (chat is not None and chat["status"] in WORKING) or (limited is not None and not limited.placed):
            raise HeldModeError("refused", _BUSY)
        if chat is None:
            raise UnknownChatError("refused", _CHANGED)
        doubt = entry["given"] == _UNKNOWN
        # Another mode is a later choice of the user, and stays. A cancelled start can leave a change on its way
        # while the chat still shows its own mode, so this sends the own mode then also.
        newest = entry["own"]
        if doubt or chat["permissionMode"] in (entry["own"], entry["given"]):
            # Only this chat, because the turn changed only this one. Its side chats keep their modes.
            # A pick of a phone at this moment wins, stricter or looser.
            newest = await _change(client, chat_id, entry["own"], chat["permissionMode"], stored, None)
        else:
            _forget(chat_id)
        return newest if doubt or newest != entry["own"] else None


async def _chat(client: T3Client, chat_id: str) -> dict[str, Any] | None:
    """Read one chat of the engine's list.

    Args:
        client: The engine's client.
        chat_id: The chat.

    Returns:
        The summary, or ``None`` when the list does not have it.
    """
    return next((row for row in await client.call("threads", "list") if row["id"] == chat_id), None)


def _start(work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
    """Start work that goes on when its caller ends.

    Args:
        work: The work.

    Returns:
        Its task.
    """
    task = asyncio.create_task(work)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


async def _finish(work: Coroutine[Any, Any, T]) -> T:
    """Do work to its end, also when the caller is cancelled. The cancel goes on after it.

    A change of a mode can replace a pick that only its answer tells, so nobody may leave before the answer.

    Args:
        work: The work.

    Returns:
        Its answer.
    """
    task = _start(work)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as error:
            cancelled = error
    if cancelled is not None:
        # Reads the error, or asyncio logs that nobody did.
        task.exception()
        raise cancelled
    return task.result()


async def _replace(client: T3Client, chat_id: str, mode: str, expected: str | None) -> str | None:
    """Change the mode of a chat one time. The caller stored that the chat is in doubt.

    Args:
        client: The engine's client.
        chat_id: The chat.
        mode: The new mode.
        expected: The mode that Skynet read, or ``None`` to replace each mode.

    Returns:
        The newest mode that a phone or another client set after the read, or ``None``. The engine puts a stricter
        one back itself. A looser one is replaced.

    Raises:
        T3EngineError: The engine does not take the mode, or does not confirm it.
    """
    seen = () if expected is None else (expected,)
    picked = await client.call("turns", "setPermissionMode", chat_id, mode, True, *seen)
    return picked if picked in _STRICTEST_FIRST else None


def _store(chat_id: str, entry: dict[str, str] | None) -> None:
    """End the doubt about a chat.

    Args:
        chat_id: The chat.
        entry: Its entry of before, or ``None``.

    Raises:
        T3RefusedError: The entry cannot be stored, so the chat stays in doubt.
    """
    if entry is not None:
        remember(chat_id, entry["own"], entry["given"], entry["message_id"])
    elif settings.local_state_dir:
        try:
            _forget(chat_id)
        except OSError as error:
            raise T3RefusedError("refused", "The permission mode of this chat cannot be stored.") from error


async def _change(
    client: T3Client,
    chat_id: str,
    mode: str,
    expected: str | None,
    before: dict[str, str] | None,
    after: dict[str, str] | None,
    message_id: str | None = None,
) -> str:
    """Change the mode of a chat. Each change goes through here, and the caller holds :func:`changing`.

    The chat is in doubt until the answer is known. So no other change can write its entry in the meantime.

    Args:
        client: The engine's client.
        chat_id: The chat.
        mode: The new mode.
        expected: The mode that Skynet read, or ``None`` to replace each mode.
        before: The entry of the chat. It comes back when the engine changed nothing.
        after: The entry of the chat after the change.
        message_id: The message of a turn with a limit. A newer pick then becomes the chat's own mode. Without it, a
            newer pick wins.

    Returns:
        The mode that the chat has then, or the newer pick.

    Raises:
        T3EngineError: The engine does not take the mode or does not confirm it, or an entry cannot be stored. When
            the chat stays in doubt, it gets the strictest mode in the background.
    """
    doubt_id = before["message_id"] if before is not None else ""

    async def work() -> str:
        """Change the mode until no newer pick comes."""
        newest, entry = mode, after
        if settings.local_state_dir:
            remember(chat_id, _STRICTEST_FIRST[0], _UNKNOWN, doubt_id)
        try:
            try:
                picked = await _replace(client, chat_id, mode, expected)
            except T3EngineError as error:
                if not isinstance(error, T3DisconnectedError) or error.reason == NOT_SENT:
                    _store(chat_id, before)
                raise
            if picked is not None and message_id is not None:
                newest, picked = picked, None
                entry = {"own": newest, "given": stricter(mode, newest), "message_id": message_id}
            while picked is not None:
                newest = picked
                chat = await _chat(client, chat_id)
                if chat is None or chat["permissionMode"] == newest:
                    break
                picked = await _replace(client, chat_id, newest, chat["permissionMode"])
            _store(chat_id, entry)
        except T3EngineError:
            # Finds no doubt when the entry of before came back.
            give_back_later(client, chat_id, doubt_id)
            raise
        return newest

    return await _finish(work())


async def limit(client: T3Client, chat_id: str, mode: str, expected: str, message_id: str) -> None:
    """Give a chat the mode of a turn with a limit. A pick that this replaces becomes the chat's own mode.

    The caller holds :func:`changing` and called :func:`remember`. No pick in Skynet can come between, so a pick that
    the engine tells is newer than the stored one.

    Args:
        client: The engine's client.
        chat_id: The chat.
        mode: The mode of the turn.
        expected: The mode that Skynet read.
        message_id: The message of the turn.

    Raises:
        T3EngineError: The engine does not take the mode, or a pick cannot be stored.
    """
    entry = _read().get(chat_id)
    await _change(client, chat_id, mode, expected, entry, entry, message_id)


async def set_newest(client: T3Client, chat_id: str, mode: str, expected: str) -> str:
    """Give a chat a mode, but let a newer pick on a phone win. The caller holds :func:`changing`.

    Args:
        client: The engine's client.
        chat_id: The chat.
        mode: The mode.
        expected: The mode that Skynet read.

    Returns:
        The mode that the chat has then.

    Raises:
        T3EngineError: The engine does not take the mode, or does not confirm it.
    """
    entry = _read().get(chat_id)
    return await _change(client, chat_id, mode, expected, entry, entry)


def check(chat_id: str) -> None:
    """Refuse a message to a chat in doubt. The caller holds :func:`changing`.

    Args:
        chat_id: The chat.

    Raises:
        HeldModeError: The answer of a change is lost, so nobody knows the mode of the message.
        T3RefusedError: The stored modes cannot be read.
    """
    entry = _read().get(chat_id)
    if entry is not None and entry["given"] == _UNKNOWN:
        raise HeldModeError("refused", _CHANGED)


def check_move(chat_id: str) -> None:
    """Refuse to move a chat that can have a looser mode than its own. The caller holds :func:`changing`.

    The other computer takes the mode that the chat has now, and Skynet cannot give the own one back there.

    Args:
        chat_id: The chat.

    Raises:
        HeldModeError: The chat is in doubt, or its own mode is stricter.
        T3RefusedError: The stored modes cannot be read.
    """
    check(chat_id)
    entry = _read().get(chat_id)
    if entry is not None and stricter(entry["own"], entry["given"]) != entry["given"]:
        raise HeldModeError("refused", _CHANGED)


async def move(client: T3Client, method: str, chat_id: str, *args: Any) -> Any:
    """Move a chat to another computer now, or as soon as it does not work and has its own mode.

    Args:
        client: The engine's client.
        method: ``start`` or ``retry``.
        chat_id: The chat.
        args: The other arguments of the method.

    Returns:
        The engine's answer to the method.

    Raises:
        T3RefusedError: The chat can have a looser mode than its own, or the engine does not take the move.
        T3EngineError: The engine did not answer. The move can still begin later.
    """
    async with changing(chat_id):
        check_move(chat_id)
        try:
            result = await client.call("handoff", method, chat_id, *args)
            if not owes(chat_id):
                await client.call("handoff", "proceed", chat_id, "start")
            return result
        finally:
            # Also after a lost answer, because the engine can have the move.
            _move_later(client, chat_id)


def _move_later(client: T3Client, chat_id: str) -> None:
    """Let a move that waits begin in the background, until no move waits or the client closes.

    An engine that stops forgets the moves that wait.

    Args:
        client: The engine's client.
        chat_id: The chat.
    """

    async def waits() -> None:
        """Look again after each wait, and repair the mode of a free chat."""
        held_since: float | None = None
        while True:
            await asyncio.sleep(_MOVE_SECONDS)
            if client.closed:
                return
            late = held_since is not None and time.monotonic() - held_since > _HELD_SECONDS
            try:
                async with changing(chat_id):
                    answer = await client.call("handoff", "proceed", chat_id, _move_step(chat_id, late))
                    if late and answer == "held":
                        # The engine cannot read the agent's request, and a go does not help.
                        answer = await client.call("handoff", "proceed", chat_id, "end")
            except T3EngineError:
                continue
            if answer == "busy":
                held_since = None
            elif answer == "held":
                held_since = held_since or time.monotonic()
                with suppress(T3RefusedError):
                    if (entry := _read().get(chat_id)) is not None:
                        await give_back(client, chat_id, entry["message_id"])
            else:
                return

    name = f"move {id(client)} {chat_id}"
    if not client.closed and not any(task.get_name() == name and not task.done() for task in _tasks):
        _start(waits()).set_name(name)


def _move_step(chat_id: str, late: bool) -> str:
    """Choose what the engine does with a move that waits. The caller holds :func:`changing`.

    Args:
        chat_id: The chat.
        late: Whether the free chat waited too long for its own mode.

    Returns:
        ``go``, ``hold`` or ``end``. A late chat still leaves with a mode that is stricter than its own.
    """
    with suppress(T3RefusedError):
        if late:
            check_move(chat_id)
        if late or not owes(chat_id):
            return "go"
    return "end" if late else "hold"


def give_back_later(client: T3Client, chat_id: str, message_id: str) -> bool:
    """Give a chat its own mode back in the background. Try until it works or the client closes.

    A new engine has a new client, and :func:`sync` pays the debts at its start.

    Args:
        client: The engine's client.
        chat_id: The chat.
        message_id: The message of the entry. Another entry ends the tries.

    Returns:
        False when the tries go on already, or the client is closed.
    """

    async def tries() -> None:
        """Try again after each wait."""
        while True:
            await asyncio.sleep(_RETRY_SECONDS)
            if client.closed or await _give_back(client, chat_id, message_id):
                return

    name = f"{id(client)} {chat_id} {message_id}"
    if client.closed or any(task.get_name() == name and not task.done() for task in _tasks):
        return False
    _start(tries()).set_name(name)
    return True


async def _give_back(client: T3Client, chat_id: str, message_id: str) -> bool:
    """Take the lock of a chat and give it its own mode back. Try again later when that fails.

    Args:
        client: The engine's client.
        chat_id: The chat.
        message_id: The message of the turn that ended.

    Returns:
        False when the engine did not take it.
    """
    async with lock(chat_id):
        try:
            # A change that is open now is no doubt.
            async with changing(chat_id):
                entry = _read().get(chat_id)
            if entry is not None and entry["message_id"] == message_id:
                try:
                    await _pay(client, chat_id, entry)
                except UnknownChatError:
                    # The archived chats can show later than the others. With the whole list, the tries end, because the
                    # chat may never show. Its entry waits for the next message, pick or engine start.
                    if not await client.call("threads", "isGone", chat_id):
                        raise
            return True
        except (T3EngineError, OSError) as error:
            # The list of the chats can show the end of the turn later than the turn itself.
            if give_back_later(client, chat_id, message_id):
                logger.warning("A chat did not get its own permission mode back: %s", type(error).__name__)
            return False


async def give_back(client: T3Client, chat_id: str, message_id: str) -> bool:
    """Give a chat its own mode back. A cancelled caller does not stop it.

    Args:
        client: The engine's client.
        chat_id: The chat.
        message_id: The message of the turn that ended. A newer turn of the chat keeps its mode.

    Returns:
        False when the engine did not take it yet. The next turn and the next start of the engine try again too.
    """
    return await asyncio.shield(_start(_give_back(client, chat_id, message_id)))


@asynccontextmanager
async def for_user(client: T3Client, chat_id: str, *, joins: bool = False) -> AsyncGenerator[None]:
    """Hold the chat while the user starts a message, so that it does not run with the mode of an unwatched turn.

    Args:
        client: The engine's client.
        chat_id: The chat.
        joins: Whether the message goes into the turn that works now.

    Yields:
        Nothing.

    Raises:
        T3RefusedError: The chat still has that mode.
    """
    async with lock(chat_id):
        await settle(client, chat_id, None, joins=joins)
        yield


async def settle(client: T3Client, chat_id: str, asked: str | None, *, joins: bool = False) -> str | None:
    """Do the same for a message, and choose its mode. The caller holds the lock of the chat.

    Args:
        client: The engine's client.
        chat_id: The chat.
        asked: The mode of the message, or ``None`` for the chat's own.
        joins: Whether the message goes into the turn that works now.

    Returns:
        The mode for the message. A pick on a phone during this wins, and so does the mode of a chat in doubt. A
        composer that still shows the mode of the unwatched turn does not choose it, so the stricter one of the two
        modes wins then. A message that joins gets the mode of the turn.

    Raises:
        HeldModeError: The chat still has that mode.
        T3RefusedError: The stored modes cannot be read.
    """
    limited = _limited(chat_id)
    # A change that is open now is no doubt.
    async with changing(chat_id):
        entry = _read().get(chat_id)
    if entry is None and limited is not None:
        entry = {"own": str(limited.given), "given": str(limited.given)}
    if entry is None:
        return asked
    own, given = entry["own"], entry["given"]
    if own == given and stricter(asked or own, given) == (asked or own):
        # The turn has the chat's own mode, and the message does not widen it.
        return asked
    try:
        # A composer with a mode that allows less than the turn does not join it.
        if joins and given != _UNKNOWN and min(given, own, asked or own, key=_STRICTEST_FIRST.index) == given:
            chat = await _chat(client, chat_id)
            if chat is not None and chat["status"] in WORKING and chat["permissionMode"] == given:
                return given
        newest = await _pay(client, chat_id, entry)
    except HeldModeError:
        raise
    except (T3EngineError, OSError) as error:
        # No turn works, so there is nothing to stop.
        raise HeldModeError("refused", _CHANGED) from error
    if newest is not None:
        # The pick came after the message, or can have.
        return newest
    return stricter(own, given) if asked == given else asked


@asynccontextmanager
async def copying(client: T3Client, chat_id: str, new_chat_id: str) -> AsyncGenerator[None]:
    """Hold a chat while the engine copies it, and store that the copy gets the chat's own mode.

    An unwatched turn that starts in between would give the copy its mode, and no entry. A pick of the user in between
    would leave the older mode in the entry.

    Args:
        client: The engine's client.
        chat_id: The chat.
        new_chat_id: The copy.

    Yields:
        Nothing.

    Raises:
        HeldModeError: The chat is in doubt, or the id of the copy is in use now.
        T3RefusedError: The mode cannot be stored.
    """
    async with lock(chat_id), changing(chat_id):
        check(chat_id)
        # Two copies that wait for each other would never end.
        if changing(new_chat_id).locked():
            raise HeldModeError("refused", _CHANGED)
        async with changing(new_chat_id):
            stored = _read()
            entry = stored.get(chat_id)
            if entry is not None:
                remember(new_chat_id, entry["own"], entry["given"], "")
            try:
                yield
            except T3EngineError as error:
                if isinstance(error, T3DisconnectedError) and error.reason != NOT_SENT:
                    give_back_later(client, new_chat_id, "")
                elif entry is not None:
                    _store(new_chat_id, stored.get(new_chat_id))
                raise


async def deleted(chat_id: str) -> None:
    """Drop the entry of a chat that the engine deleted. A failure only leaves it for the next engine start.

    Args:
        chat_id: The chat.
    """
    try:
        async with changing(chat_id):
            _forget(chat_id)
    except (T3EngineError, OSError) as error:
        logger.warning("The stored permission mode of a deleted chat stays: %s", type(error).__name__)


async def sync(client: T3Client) -> None:
    """Give each chat its own mode back after a start of the engine, and forget the chats that the engine lost.

    Args:
        client: The client of the engine.
    """
    for chat_id, entry in _read().items():
        if await give_back(client, chat_id, entry["message_id"]):
            # A chat that the engine cannot show now keeps its entry, and so do the others.
            with suppress(T3EngineError, OSError):
                async with changing(chat_id):
                    if chat_id in _read() and await client.call("threads", "isGone", chat_id):
                        _forget(chat_id)
