"""Rewind a chat to before one of its messages.

* ``GET  /agent/conversations/{id}/rewind`` — what a rewind to a message can undo.
* ``POST /agent/conversations/{id}/rewind`` — remove that message and everything after it, at once.

The rewind follows the chat's own CLI. The turns leave the stored chat here, and
the CLI's session before the chat's next turn (``rewind_cli_session``). Files go
back only when the user asks for it. A chat in its own worktree gets them from
Skynet's Git checkpoints. A chat in its project folder gets them from its CLI,
when the CLI itself can restore them.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ...config import settings
from ...local import chat_checkpoints, chat_worktrees, cli_accounts, turn_checkpoints
from ...local.chat_providers import registry
from ...local.chat_providers.base import ROLLBACK_CAPABILITIES
from ...local.chat_providers.file_rewind import FileRestoreError, RewindPoint, can_restore_files, restore_files
from ...local.cli_accounts import AccountError
from ...local.picked_folders import is_picked
from ...local.worktrees import WorktreeError, is_managed
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.cli_turn import (
    CLI_FORK_FILE,
    CLI_SESSION_FILE,
    chat_lock,
    cli_turn_running,
    read_cli_file,
    rewind_cli_session,
)
from ...storage.code_state import mark_rewound
from ...storage.models import AgentConversationModel, AgentMessageModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .agent_history import (
    ACTIVITY_QUESTION,
    WITHOUT_TRAINING,
    ends_on_question,
    is_steer,
    kept_session_index,
    turns_before_user_turn,
)
from .chat_turns import chat_turns
from .generalist_agent import _turn_order_lock
from .late_subagents import forget_deleted_turns

logger = logging.getLogger(__name__)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_USER_TURNS_TEXT = "How many user messages, from the start, the chat keeps."


# What a rewind to one message can undo.
class RewindOptions(BaseModel):
    conversation: bool = Field(description="False when the chat's CLI cannot take back turns.")
    files: bool = Field(description="True when the chat's CLI has files to put back for this message.")


class RewindRequest(BaseModel):
    user_turns: int = Field(ge=0, description=_USER_TURNS_TEXT)
    restore_files: bool = Field(default=False, description="Whether the CLI also puts its files back.")


class RewindResponse(BaseModel):
    files_restored: bool


@dataclass(frozen=True)
class _Rewind:
    """What a rewind does to a chat."""

    # The messages that it removes, oldest first.
    removed: list[int]
    # The CLI session index of the last kept turn (``kept_session_index``).
    index: tuple[str, int] | None
    # Whether the kept chat ends on a question to the user.
    asks: bool
    # Whether the chat's CLI can take back turns.
    allowed: bool
    # The CLI's side of the rewind, or ``None`` when its session did not run the first removed message.
    point: RewindPoint | None


def _state_file(conversation_id: str) -> Path:
    """Return the file that names a Mac app chat's CLI session.

    Args:
        conversation_id: The chat.

    Returns:
        The file's path.
    """
    return local_workspace(conversation_id) / CLI_SESSION_FILE


def _owned_chat(session: Session, conversation_id: str, username: str, *, lock: bool = False) -> AgentConversationModel:
    """Load a chat of the caller.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat.
        username: The caller.
        lock: Whether to keep new turns out until the transaction ends.

    Returns:
        The chat.

    Raises:
        DomainError: 404 when there is no such chat, or it is another person's.
    """
    query = select(AgentConversationModel).where(
        AgentConversationModel.id == conversation_id, AgentConversationModel.username == username
    )
    row = session.scalars(query.with_for_update(key_share=True) if lock else query).first()
    if row is None:
        raise DomainError("agent.conversation.not_found", status=404)
    return row


def _rewind_point(conversation_id: str, first: AgentMessageModel) -> RewindPoint | None:
    """Find a message in the chat's CLI session.

    Args:
        conversation_id: The chat.
        first: The first message that the rewind removes.

    Returns:
        The message's place, or ``None`` when the session did not run it, or is still the source's of a fork.
    """
    state_file = _state_file(conversation_id)
    state = read_cli_file(state_file) or {}
    index = (first.router_metadata or {}).get("cli_session")
    if is_steer(first) or not isinstance(index, dict) or state_file.with_name(CLI_FORK_FILE).exists():
        return None
    provider, resume_id, cwd, turns = (state.get(name) for name in ("provider", "resume_id", "cwd", "turns"))
    reached = index.get("turns")
    if not (isinstance(provider, str) and isinstance(resume_id, str) and isinstance(cwd, str)):
        return None
    # The session's count includes the turns of an earlier rewind that waits for the next turn.
    if index.get("session") != state.get("session") or not isinstance(turns, int) or not isinstance(reached, int):
        return None
    try:
        account = cli_accounts.recorded(provider, state_file.parent) or cli_accounts.FIRST
        env = cli_accounts.folder_env(provider, account)
    except AccountError:
        return None
    return RewindPoint(provider, resume_id, Path(cwd), env, turns - reached + 1)


def _can_roll_back(conversation_id: str, msgs: list[AgentMessageModel]) -> bool:
    """Tell whether the CLI that a chat uses can take back turns.

    Args:
        conversation_id: The chat.
        msgs: Its messages, oldest first.

    Returns:
        False only for a CLI that declares no rollback.
    """
    provider = (read_cli_file(_state_file(conversation_id)) or {}).get("provider")
    factory = registry.PROVIDERS.get(provider) if isinstance(provider, str) else None
    if factory is None:
        resolved = registry.resolve(next((m.model for m in reversed(msgs) if m.model), None))
        factory = resolved[0] if resolved else None
    return factory is None or bool(factory.capabilities & ROLLBACK_CAPABILITIES)


def _read_rewind(session: Session, conversation_id: str, user_turns: int) -> _Rewind:
    """Work out what a rewind removes. Changes nothing.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat.
        user_turns: How many user messages stay.

    Returns:
        The rewind.
    """
    msgs = (
        session.query(AgentMessageModel)
        .options(*WITHOUT_TRAINING)
        .filter(AgentMessageModel.conversation_id == conversation_id)
        .order_by(AgentMessageModel.created_at.asc(), AgentMessageModel.id.asc())
        .all()
    )
    kept = turns_before_user_turn(msgs, user_turns)
    removed = msgs[len(kept) :]
    # Only the Mac app runs host CLIs.
    local = settings.local_mode
    return _Rewind(
        removed=[m.id for m in removed],
        index=kept_session_index(kept, any(is_steer(m) for m in removed)),
        asks=bool(kept) and ends_on_question(kept[-1].role, kept[-1].tool_calls),
        allowed=not local or _can_roll_back(conversation_id, msgs),
        point=_rewind_point(conversation_id, removed[0]) if local and removed else None,
    )


def _check(engine: Engine, conversation_id: str, username: str, user_turns: int) -> _Rewind:
    """Check that a chat can be rewound now.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        username: The caller.
        user_turns: How many user messages stay.

    Returns:
        The rewind.

    Raises:
        DomainError: 404 for a chat that is not the caller's, 409 while a turn runs or when the CLI cannot.
    """
    with Session(engine) as session:
        if chat_turns.may_run(_owned_chat(session, conversation_id, username)):
            raise DomainError("agent.rewind.running", status=409)
        rewind = _read_rewind(session, conversation_id, user_turns)
    if not rewind.allowed:
        raise DomainError("agent.rewind.unsupported", status=409)
    return rewind


@dataclass(frozen=True)
class _Folder:
    """Where a local chat works, as a file restore sees it."""

    # The folder that holds the chat's checkpoints: its worktree, or the project when the worktree is gone.
    path: Path | None
    # Whether the chat has a worktree, so that its own CLI must not restore files there.
    worktree: bool
    # Whether no other chat works in the same files.
    isolated: bool


def _folder(engine: Engine, conversation_id: str) -> _Folder:
    """Find where a chat works.

    Args:
        engine: The chat database.
        conversation_id: The chat.

    Returns:
        The folder; empty for a chat with none.
    """
    with Session(engine) as session:
        chat = session.get(AgentConversationModel, conversation_id)
        record = chat_worktrees.get(session, conversation_id)
        if chat is None or record is None:
            folder = chat_worktrees.work_folder(session, chat) if chat is not None else None
            readable = folder and is_picked(folder, settings.local_state_dir)
            return _Folder(Path(folder) if folder and readable else None, worktree=False, isolated=False)
        if not record.worktree_path:
            return _Folder(None, worktree=True, isolated=False)
        path, isolated = Path(record.worktree_path), chat_worktrees.is_isolated(session, conversation_id)
        if not path.is_dir():
            # All worktrees of a repository share the checkpoints, and a restore makes this one again.
            isolated = isolated and is_managed(record.worktree_path)
            path = Path(record.project_path)
        if not is_picked(record.project_path, settings.local_state_dir):
            return _Folder(None, worktree=True, isolated=False)
        return _Folder(path, worktree=True, isolated=isolated)


async def _has_files(engine: Engine, conversation_id: str, user_turns: int, rewind: _Rewind) -> bool:
    """Tell whether a rewind has files to put back. Starts no CLI.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        user_turns: How many user messages stay.
        rewind: The rewind.

    Returns:
        True when :func:`_put_files_back` would have something to do.
    """
    if not settings.local_mode or not rewind.removed:
        return False
    folder = await asyncio.to_thread(_folder, engine, conversation_id)
    if folder.worktree:
        return (
            folder.isolated
            and folder.path is not None
            and await chat_checkpoints.has(folder.path, conversation_id, user_turns)
        )
    return rewind.point is not None and await asyncio.to_thread(can_restore_files, rewind.point)


async def _put_files_back(engine: Engine, conversation_id: str, user_turns: int, rewind: _Rewind) -> None:
    """Put the files back to where they were before the first removed message.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        user_turns: How many user messages stay.
        rewind: The rewind.

    Raises:
        DomainError: 409 when there is nothing to put back, 502 when the restore fails.
    """
    if not await _has_files(engine, conversation_id, user_turns, rewind):
        raise DomainError("agent.rewind.files_unavailable", status=409)
    try:
        worktree = await asyncio.to_thread(chat_worktrees.restore_missing, engine, conversation_id)
        if worktree is not None:
            await chat_checkpoints.restore(worktree, conversation_id, user_turns)
        elif rewind.point is not None:
            await restore_files(rewind.point)
    except (FileRestoreError, WorktreeError, chat_checkpoints.CheckpointError) as exc:
        raise DomainError("agent.rewind.files_failed", status=502) from exc


async def _drop_later_checkpoints(engine: Engine, conversation_id: str, user_turns: int) -> None:
    """Drop the checkpoints of the removed turns; never raise.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        user_turns: How many user messages stay.
    """
    try:
        folder = await asyncio.to_thread(_folder, engine, conversation_id)
        if folder.path is not None:
            await chat_checkpoints.delete(folder.path, conversation_id, after_turn=user_turns)
    except Exception:
        logger.exception("Could not drop the checkpoints of removed turns")


def _commit(engine: Engine, conversation_id: str, username: str, user_turns: int) -> None:
    """Remove the turns from the stored chat and note the cut for the CLI's session.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        username: The caller.
        user_turns: How many user messages stay.

    Raises:
        DomainError: 404 for a chat that is not the caller's, 409 when a turn started meanwhile,
            502 when the cut cannot be stored.
    """
    state_file = _state_file(conversation_id)
    noted = False
    try:
        with Session(engine) as session:
            row = _owned_chat(session, conversation_id, username, lock=True)
            if chat_turns.may_run(row):
                raise DomainError("agent.rewind.running", status=409)
            rewind = _read_rewind(session, conversation_id, user_turns)
            if not rewind.removed:
                return
            session.execute(delete(AgentMessageModel).where(AgentMessageModel.id.in_(rewind.removed)))
            mark_rewound(session, conversation_id)
            row.activity = ACTIVITY_QUESTION if rewind.asks else None
            row.updated_at = row.last_seen_at = datetime.now(UTC)
            session.flush()
            if settings.local_mode:
                # Before the commit: a stop between the two must not leave removed turns that the model still reads.
                noted = True
                rewind_cli_session(state_file, rewind.index)
            session.commit()
    except (SQLAlchemyError, OSError) as exc:
        logger.exception("Could not rewind chat %s", conversation_id)
        if noted:
            # The turns are still in the chat, so the next turn gives them to the CLI again in a new session.
            rewind_cli_session(state_file, None)
        raise DomainError("agent.rewind.failed", status=502) from exc
    forget_deleted_turns(engine, conversation_id)


def create_chat_rewind_router(*, job_store) -> APIRouter:
    """Build the router that rewinds chats.

    Args:
        job_store: Job-store instance whose engine backs the routes.

    Returns:
        The router.
    """
    router = APIRouter()

    @router.get(
        "/agent/conversations/{conversation_id}/rewind",
        response_model=RewindOptions,
        summary="Tell what a rewind to one message can undo",
    )
    async def rewind_options(
        conversation_id: str,
        user: AuthenticatedUserDep,
        user_turns: Annotated[int, Query(ge=0, description=_USER_TURNS_TEXT)],
    ) -> RewindOptions:
        """Tell what a rewind can undo. Starts no CLI and changes nothing.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the chat.
            user_turns: How many user messages the rewind keeps.

        Returns:
            Whether the conversation can go back, and whether its CLI has files to put back.
        """

        def read() -> _Rewind:
            """Read the rewind.

            Returns:
                The rewind.
            """
            with Session(job_store.engine) as session:
                _owned_chat(session, conversation_id, user.username)
                return _read_rewind(session, conversation_id, user_turns)

        rewind = await asyncio.to_thread(read)
        await turn_checkpoints.settled(conversation_id)
        files = rewind.allowed and await _has_files(job_store.engine, conversation_id, user_turns, rewind)
        return RewindOptions(conversation=rewind.allowed, files=files)

    @router.post(
        "/agent/conversations/{conversation_id}/rewind",
        response_model=RewindResponse,
        summary="Remove a message and everything after it from a chat",
    )
    async def rewind_conversation(
        conversation_id: str, req: RewindRequest, user: AuthenticatedUserDep
    ) -> RewindResponse:
        """Rewind a chat at once, files first: when they cannot go back, nothing changes.

        Args:
            conversation_id: The chat.
            req: How many user messages stay, and whether the CLI restores its files.
            user: Authenticated caller; must own the chat.

        Returns:
            Whether files were put back.

        Raises:
            DomainError: 404 when the chat is unknown or not the caller's; 409 while a turn runs, when the
                CLI cannot take back turns, or when it has no files to put back; 502 when the file restore
                or the rewind fails.
        """
        chat = (job_store.engine, conversation_id, user.username, req.user_turns)
        await asyncio.to_thread(_check, *chat)
        if not settings.local_mode:
            if req.restore_files:
                raise DomainError("agent.rewind.files_unavailable", status=409)
            await asyncio.to_thread(_commit, *chat)
            return RewindResponse(files_restored=False)
        state_file = _state_file(conversation_id)
        order, session_lock = _turn_order_lock(conversation_id), chat_lock(state_file)
        # The checkpoint of the last turn holds the session lock for a moment.
        await turn_checkpoints.settled(conversation_id)
        # A turn takes these locks when it starts, so none can start until the rewind ends.
        if order.locked() or session_lock.locked() or cli_turn_running(state_file):
            raise DomainError("agent.rewind.running", status=409)
        async with order, session_lock:
            if req.restore_files:
                rewind = await asyncio.to_thread(_check, *chat)
                await _put_files_back(job_store.engine, conversation_id, req.user_turns, rewind)
            await asyncio.to_thread(_commit, *chat)
            await _drop_later_checkpoints(job_store.engine, conversation_id, req.user_turns)
        return RewindResponse(files_restored=req.restore_files)

    return router
