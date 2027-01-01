"""The worktree of each local chat: its record, who else uses it, and the step before a turn.

Ported from T3 Code (``ThreadLaunchService.ts``, ``WorktreeSetupTracker.ts``,
``CheckpointRestoreSafety.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.

A chat with a ``chat_worktrees`` row works in a worktree, and every other chat in its project
folder. The row stays after the chat, so the user can still delete the worktree. The app also
runs before the table's migration: then no chat has a worktree.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncGenerator, Iterable
from pathlib import Path
from typing import Any
from weakref import WeakSet

from sqlalchemy import inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..config import settings
from ..storage.models import AgentConversationModel, ChatWorktreeModel
from . import worktrees
from .picked_folders import is_picked, record_worktree
from .t3 import worktree_folder
from .worktrees import WorktreeError

logger = logging.getLogger(__name__)

CREATING = "Creating worktree"
RUNNING_SETUP = "Running setup command"
_LOCAL_PROVIDER = "local"
# The databases whose migration ran. A table never goes away while the app runs.
_migrated: WeakSet[Engine] = WeakSet()


def is_available(session: Session) -> bool:
    """Tell whether chats can have worktrees here.

    Args:
        session: Active SQLAlchemy session.

    Returns:
        True in the desktop app after the table's migration.
    """
    if not settings.local_mode:
        return False
    engine = session.get_bind().engine
    if engine not in _migrated:
        if not inspect(session.connection()).has_table(ChatWorktreeModel.__tablename__):
            return False
        _migrated.add(engine)
    return True


def load(session: Session, conversation_ids: Iterable[str]) -> dict[str, ChatWorktreeModel]:
    """Load the worktree records of chats.

    Args:
        session: Active SQLAlchemy session.
        conversation_ids: The chats.

    Returns:
        The records by chat; a chat with no entry works in its project folder.
    """
    ids = list(conversation_ids)
    if not ids or not is_available(session):
        return {}
    rows = session.scalars(select(ChatWorktreeModel).where(ChatWorktreeModel.conversation_id.in_(ids)))
    return {row.conversation_id: row for row in rows}


def get(session: Session, conversation_id: str) -> ChatWorktreeModel | None:
    """Load one chat's worktree record.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat.

    Returns:
        The record, or ``None`` for a chat that works in its project folder.
    """
    return load(session, [conversation_id]).get(conversation_id)


def bind(
    session: Session,
    conversation_id: str,
    username: str,
    project: str | None,
    *,
    path: str | None = None,
    base: str | None = None,
    from_origin: bool = False,
) -> None:
    """Choose where a chat with no message yet will work.

    Args:
        session: Active SQLAlchemy session; the caller commits it.
        conversation_id: The chat.
        username: Its owner.
        project: The project folder of a worktree chat; ``None`` for a chat with no worktree.
        path: A worktree to use again; ``None`` for a new one at the first message.
        base: The branch that a new worktree starts from; ``None`` for the current one.
        from_origin: Whether a new worktree starts from the branch on its remote.

    Raises:
        WorktreeError: ``agent.worktree.invalid`` when ``path`` is not a worktree of the project, or when
            this app cannot have worktrees yet.
    """
    row = get(session, conversation_id)
    if project is None:
        if row is not None:
            session.delete(row)
            session.flush()
        return
    if not is_available(session):
        raise WorktreeError("agent.worktree.invalid", "Worktrees need the newest version of the app. Restart it.")
    found = None
    if path is not None:
        found = worktrees.find_reusable(project, path)
        if found is None:
            raise WorktreeError("agent.worktree.invalid", f"{path} is not a worktree of this project.")
        # The composer reads files there before the first message.
        record_worktree(found.path, project, settings.local_state_dir)
    if row is None:
        row = ChatWorktreeModel(conversation_id=conversation_id)
        session.add(row)
    row.username = username
    row.project_path = project
    row.worktree_path = str(found.path) if found else None
    row.branch = found.branch if found else None
    row.base = None if found else base
    row.from_origin = False if found else from_origin
    row.setup_pending = True
    session.flush()


def inherit(session: Session, source_id: str, fork_id: str, username: str) -> None:
    """Give a fork the worktree of its source, as T3 Code does.

    Args:
        session: Active SQLAlchemy session; the caller commits it.
        source_id: The source chat.
        fork_id: The fork.
        username: The fork's owner.
    """
    source = get(session, source_id)
    if source is None or source.username != username:
        return
    session.add(
        ChatWorktreeModel(
            conversation_id=fork_id,
            username=username,
            project_path=source.project_path,
            worktree_path=source.worktree_path,
            branch=source.branch,
            base=source.base,
            from_origin=source.from_origin,
            setup_pending=source.worktree_path is None,
        )
    )
    session.flush()


def forget_unmade(session: Session, conversation_ids: Iterable[str]) -> None:
    """Drop the records of deleted chats whose worktree was never made. The others stay for the user's answer.

    Args:
        session: Active SQLAlchemy session; the caller commits it.
        conversation_ids: The deleted chats.
    """
    for row in load(session, conversation_ids).values():
        if row.worktree_path is None:
            session.delete(row)


def work_folder(session: Session, chat: AgentConversationModel) -> str | None:
    """Give the folder that a local chat works in.

    Args:
        session: Active SQLAlchemy session.
        chat: The chat.

    Returns:
        Its worktree, else its project folder; ``None`` for a chat with no local folder.
    """
    if chat.repo_provider != _LOCAL_PROVIDER:
        return None
    row = get(session, chat.id)
    return (row.worktree_path if row is not None else None) or chat.repo_path or None


def _other_folders(session: Session, conversation_id: str) -> list[str]:
    """List the folders that the other chats on this computer work in.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat that asks.

    Returns:
        The worktree or project folder of each other chat that still exists.
    """
    chats = session.execute(
        select(AgentConversationModel.id, AgentConversationModel.repo_path).where(
            AgentConversationModel.id != conversation_id, AgentConversationModel.repo_provider == _LOCAL_PROVIDER
        )
    ).all()
    # One query for all: a list of ids can pass the database's parameter limit.
    paths: dict[str, str | None] = {}
    if is_available(session):
        rows = session.execute(select(ChatWorktreeModel.conversation_id, ChatWorktreeModel.worktree_path))
        paths = {row.conversation_id: row.worktree_path for row in rows}
    folders = {paths.get(chat_id) or repo_path for chat_id, repo_path in chats}
    return [folder for folder in folders if folder]


def in_use(session: Session, conversation_id: str, path: str) -> bool:
    """Tell whether another chat works in a worktree. Blocking: it asks the chat engine, so call it in a worker thread.

    The engine moves chats between worktrees itself, and this database does not know the place of such a chat.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat that asks; it can be deleted already.
        path: The worktree.

    Returns:
        True when a deletion would take the folder of another chat.

    Raises:
        WorktreeError: The engine does not answer, so nobody knows.
    """
    engine_folders = worktree_folder.chat_folders()
    if engine_folders is None:
        raise WorktreeError(
            "agent.worktree.remove_failed",
            f"The chat engine does not answer, so Skynet cannot tell whether another chat works in {path}.",
        )
    others = [folder for chat_id, folder in engine_folders.items() if chat_id != conversation_id]
    real = Path(os.path.realpath(path))
    return any(
        Path(os.path.realpath(other)).is_relative_to(real)
        for other in (*_other_folders(session, conversation_id), *others)
    )


def is_isolated(session: Session, conversation_id: str) -> bool:
    """Tell whether a file restore can change only this chat's files (T3's ``isCheckpointRestoreIsolated``).

    Blocking: it asks the chat engine, so call it in a worker thread.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat.

    Returns:
        False for a chat in its project folder, when another chat works in the same files, or when the engine does
        not answer, so nobody knows.
    """
    row = get(session, conversation_id)
    if row is None or not row.worktree_path:
        return False
    engine_folders = worktree_folder.chat_folders()
    if engine_folders is None:
        return False
    others = [folder for chat_id, folder in engine_folders.items() if chat_id != conversation_id]
    return not worktrees.overlaps(row.worktree_path, [*_other_folders(session, conversation_id), *others])


def _store(engine: Engine, conversation_id: str, **values: Any) -> bool:
    """Change a chat's worktree record.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        **values: The columns to set.

    Returns:
        False when the record is gone.
    """
    with Session(engine) as session:
        row = get(session, conversation_id)
        if row is None:
            return False
        for name, value in values.items():
            setattr(row, name, value)
        session.commit()
    return True


def _store_branch(engine: Engine, path: str, old: str | None, new: str) -> None:
    """Save a branch's new name for every chat that shares the worktree.

    Args:
        engine: The chat database.
        path: The worktree.
        old: The name that the records have.
        new: The name now.
    """
    with Session(engine) as session:
        if is_available(session):
            for row in session.scalars(select(ChatWorktreeModel).where(ChatWorktreeModel.worktree_path == path)):
                if row.branch == old:
                    row.branch = new
            session.commit()


def _snapshot(engine: Engine, conversation_id: str) -> ChatWorktreeModel | None:
    """Read a chat's record outside a session.

    Args:
        engine: The chat database.
        conversation_id: The chat.

    Returns:
        The detached record, or ``None``.
    """
    with Session(engine) as session:
        row = get(session, conversation_id)
        if row is not None:
            session.expunge(row)
        return row


def _drop(engine: Engine, conversation_id: str) -> None:
    """Delete a chat's record.

    Args:
        engine: The chat database.
        conversation_id: The chat.
    """
    with Session(engine) as session:
        row = get(session, conversation_id)
        if row is not None:
            session.delete(row)
            session.commit()


def _make(engine: Engine, conversation_id: str, project: str, base: str | None, from_origin: bool) -> worktrees.Created:
    """Make a chat's worktree and save it.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        project: The project folder.
        base: The branch to start from.
        from_origin: Whether to start from the branch on its remote.

    Returns:
        The worktree.

    Raises:
        WorktreeError: ``agent.worktree.create_failed``. Nothing of the attempt is then left.
    """
    created = worktrees.create(project, base, from_origin)
    try:
        saved = _store(engine, conversation_id, worktree_path=created.path, branch=created.branch, setup_pending=True)
    except SQLAlchemyError as error:
        worktrees.discard(created)
        raise WorktreeError("agent.worktree.create_failed", "Could not save the worktree.") from error
    if not saved:
        worktrees.discard(created)
        raise WorktreeError("agent.worktree.create_failed", "The chat was deleted.")
    return created


async def _make_or_undo(engine: Engine, conversation_id: str, row: ChatWorktreeModel) -> str:
    """Make a chat's worktree. A stop of the turn undoes it.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        row: The chat's record.

    Returns:
        The worktree's path.

    Raises:
        WorktreeError: See :func:`_make`.
    """
    making = asyncio.create_task(
        asyncio.to_thread(_make, engine, conversation_id, row.project_path, row.base, row.from_origin)
    )
    try:
        return (await asyncio.shield(making)).path
    except asyncio.CancelledError:

        def undo(done: asyncio.Task[worktrees.Created]) -> None:
            """Remove the worktree that the stopped turn made.

            Args:
                done: The finished attempt.
            """
            if done.cancelled() or done.exception() is not None:
                return

            def remove() -> None:
                """Clear the record first, so that no turn starts in a folder that goes away."""
                try:
                    _store(engine, conversation_id, worktree_path=None, branch=None)
                except SQLAlchemyError:
                    logger.exception("The worktree of a stopped turn stays")
                    return
                worktrees.discard(done.result())

            asyncio.get_running_loop().run_in_executor(None, remove)

        making.add_done_callback(undo)
        raise


def _check_again(row: ChatWorktreeModel) -> str | None:
    """Check a stored worktree before a turn.

    Args:
        row: The chat's record.

    Returns:
        The branch that Git has there now, or ``None`` when the worktree must be made again.

    Raises:
        WorktreeError: ``agent.worktree.missing`` when the turn cannot work there.
    """
    path = str(row.worktree_path)
    if worktrees.is_removed(path):
        if row.branch and worktrees.is_managed(path):
            return None
        raise WorktreeError("agent.worktree.missing", f"The worktree folder {path} is gone.")
    found = worktrees.find_reusable(row.project_path, path)
    if found is None:
        raise WorktreeError("agent.worktree.missing", f"{path} is not a worktree of this project any more.")
    return found.branch or row.branch or ""


def _prepare_branch(engine: Engine, row: ChatWorktreeModel, branch: str, title: str) -> bool:
    """Name a new worktree's branch from the first message, and look for a setup command.

    Args:
        engine: The chat database.
        row: The chat's record.
        branch: The branch now.
        title: The first message.

    Returns:
        True when the project has a setup command to run.
    """
    path = str(row.worktree_path)
    name = worktrees.rename_branch(path, branch, title) if branch else branch
    if name != branch:
        _store_branch(engine, path, branch, name)
    return worktrees.read_project(row.project_path)["setup_command"] is not None


async def prepare(engine: Engine, conversation_id: str, title: str) -> AsyncGenerator[str | Path]:
    """Make a chat's worktree ready before a turn: make it, name its branch, and start the setup command.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        title: The user's message; it names the branch of a new worktree.

    Yields:
        A text for each step that takes time, then the worktree's folder. Nothing for a chat that
        works in its project folder.

    Raises:
        WorktreeError: ``agent.worktree.create_failed`` or ``agent.worktree.missing``.
    """
    row = await asyncio.to_thread(_snapshot, engine, conversation_id)
    if row is None:
        return
    project = row.project_path
    if not await asyncio.to_thread(is_picked, project, settings.local_state_dir):
        raise WorktreeError(
            "agent.worktree.missing" if row.worktree_path else "agent.worktree.create_failed",
            f"Open the project folder {project} in Skynet again.",
        )
    if row.worktree_path is None:
        if not await asyncio.to_thread(worktrees.is_repository, project):
            # T3 Code also works in the folder itself when it is not a Git repository.
            await asyncio.to_thread(_drop, engine, conversation_id)
            return
        yield CREATING
        await _make_or_undo(engine, conversation_id, row)
    else:
        branch = await asyncio.to_thread(_check_again, row)
        if branch is None:
            yield CREATING
            # Stored first, so a stop between the two does not lose the setup.
            await asyncio.to_thread(_store, engine, conversation_id, setup_pending=True)
            await asyncio.to_thread(worktrees.recreate, project, row.worktree_path, str(row.branch))
        elif branch and branch != row.branch:
            await asyncio.to_thread(_store_branch, engine, row.worktree_path, row.branch, branch)
    row = await asyncio.to_thread(_snapshot, engine, conversation_id)
    if row is None or not row.worktree_path:
        raise WorktreeError("agent.worktree.create_failed", "The chat was deleted.")
    path = row.worktree_path
    if row.setup_pending:
        has_command = await asyncio.to_thread(_prepare_branch, engine, row, row.branch or "", title)
        await asyncio.to_thread(_store, engine, conversation_id, setup_pending=False)
        if has_command:
            yield RUNNING_SETUP
            await asyncio.to_thread(worktrees.start_setup, project, path)
    yield Path(path)


def restore_missing(engine: Engine, conversation_id: str) -> Path | None:
    """Give a worktree chat's folder, and make a removed worktree again first.

    Args:
        engine: The chat database.
        conversation_id: The chat.

    Returns:
        The folder, or ``None`` for a chat with no worktree.

    Raises:
        WorktreeError: When the worktree is gone and Skynet cannot make it again.
    """
    row = _snapshot(engine, conversation_id)
    if row is None or not row.worktree_path:
        return None
    if _check_again(row) is None:
        # Stored first, so a stop between the two does not lose the setup.
        _store(engine, conversation_id, setup_pending=True)
        worktrees.recreate(row.project_path, row.worktree_path, str(row.branch))
    return Path(row.worktree_path)
