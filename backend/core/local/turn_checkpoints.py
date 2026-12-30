"""Take the file checkpoints around a CLI turn of a chat.

Checkpoint ``n`` holds the files after the chat's first ``n`` user messages. The baseline of a turn is taken before
the CLI starts, only when the last turn left none. The checkpoint after a turn is taken in the background, so it never
delays the reply; the chat's next turn, and a rewind, wait for it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from ..storage.models import AgentConversationModel, AgentMessageModel
from . import chat_checkpoints

logger = logging.getLogger(__name__)

# A stuck Git must not hold the chat's next turn for ever.
_WAIT_SECONDS = 60.0

_CAPTURES: dict[str, asyncio.Task[None]] = {}


def _user_turns(engine: Engine, conversation_id: str, message_id: int) -> int:
    """Count a chat's user messages up to one message.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        message_id: The last message to count.

    Returns:
        The count, steers included, as a rewind counts them.
    """
    with Session(engine) as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(AgentMessageModel)
                .where(
                    AgentMessageModel.conversation_id == conversation_id,
                    AgentMessageModel.role == "user",
                    AgentMessageModel.id <= message_id,
                )
            )
            or 0
        )


def _turns_after(
    engine: Engine, conversation_id: str, message_id: int, is_steer: Callable[[AgentMessageModel], bool]
) -> int | None:
    """Count a chat's user messages when a turn ended.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        message_id: The user message that started the turn.
        is_steer: Tells whether a row was sent into a running turn.

    Returns:
        The count with the turn's own steers, or ``None`` when the chat or the message is gone.
    """
    with Session(engine) as session:
        if session.get(AgentConversationModel, conversation_id) is None:
            return None
        if session.get(AgentMessageModel, message_id) is None:
            return None
        later = session.scalars(
            select(AgentMessageModel)
            .where(
                AgentMessageModel.conversation_id == conversation_id,
                AgentMessageModel.role == "user",
                AgentMessageModel.id > message_id,
            )
            .order_by(AgentMessageModel.id)
        )
        steers = 0
        for row in later:
            # The next turn can be stored before this count runs.
            if not is_steer(row):
                break
            steers += 1
    return _user_turns(engine, conversation_id, message_id) + steers


async def settled(conversation_id: str) -> None:
    """Wait until the checkpoint of a chat's last turn is taken.

    Args:
        conversation_id: The chat.
    """
    task = _CAPTURES.get(conversation_id)
    if task is not None:
        await asyncio.wait({task}, timeout=_WAIT_SECONDS)


async def before_turn(engine: Engine, conversation_id: str, message_id: int, folder: Path) -> bool:
    """Make sure that the files before a turn have a checkpoint; never raise for Git.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        message_id: The user message that starts the turn.
        folder: The folder that the turn works in.

    Returns:
        False when the folder has no Git repository, so that the turn needs no checkpoint.
    """
    await settled(conversation_id)
    try:
        turn = await asyncio.to_thread(_user_turns, engine, conversation_id, message_id) - 1
        if turn < 0:
            return False
        # An edit drops the turns after it, so their files are no longer a state of the chat.
        await chat_checkpoints.delete(folder, conversation_id, after_turn=turn)
        if await chat_checkpoints.has(folder, conversation_id, turn):
            return True
        return await chat_checkpoints.capture(folder, conversation_id, turn)
    except Exception:
        logger.exception("Could not take the file checkpoint before a turn")
        return True


async def _capture_after(
    engine: Engine,
    conversation_id: str,
    message_id: int,
    folder: Path,
    lock: asyncio.Lock,
    is_steer: Callable[[AgentMessageModel], bool],
) -> None:
    """Take the checkpoint of a turn that ended.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        message_id: The user message that started the turn.
        folder: The folder that the turn worked in.
        lock: The chat's CLI lock: a stopped CLI can still write until it is free.
        is_steer: Tells whether a row was sent into a running turn.
    """
    try:
        async with lock:
            turn = await asyncio.to_thread(_turns_after, engine, conversation_id, message_id, is_steer)
            if turn is None:
                return
            await chat_checkpoints.capture(folder, conversation_id, turn)
            if await asyncio.to_thread(_turns_after, engine, conversation_id, message_id, is_steer) is None:
                # The chat was deleted meanwhile, and nothing else drops the new reference.
                await chat_checkpoints.delete(folder, conversation_id, after_turn=turn - 1)
    except Exception:
        logger.exception("Could not take the file checkpoint after a turn")


def after_turn(
    engine: Engine,
    conversation_id: str,
    message_id: int,
    folder: Path,
    lock: asyncio.Lock,
    is_steer: Callable[[AgentMessageModel], bool],
) -> None:
    """Start the checkpoint of a turn that ended, also of one that stopped or failed.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        message_id: The user message that started the turn.
        folder: The folder that the turn worked in.
        lock: The chat's CLI lock.
        is_steer: Tells whether a row was sent into a running turn.
    """
    task = asyncio.create_task(_capture_after(engine, conversation_id, message_id, folder, lock, is_steer))
    _CAPTURES[conversation_id] = task

    def forget(done: asyncio.Task[None]) -> None:
        """Drop the finished task.

        Args:
            done: The task.
        """
        if _CAPTURES.get(conversation_id) is done:
            del _CAPTURES[conversation_id]

    task.add_done_callback(forget)
