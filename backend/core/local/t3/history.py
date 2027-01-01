"""Move an old chat of a local CLI to the engine with its first new message, and link the engine's chats.

A chat from before the engine keeps its messages in PostgreSQL and its memory in the CLI's own
session. :func:`old_chat` reads what Skynet stored, and :func:`create_chat` makes the engine's chat
with the same id. The engine cannot check a session of Claude Code or Codex, so this module looks for
its file first. It only checks that the file is there and never opens it.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...constants import WAKE_MARK
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.cli_turn import CLI_SESSION_FILE, read_cli_file, read_session_start
from ...storage.models import AgentConversationModel, AgentMessageModel
from .. import chat_worktrees
from ..chat_providers.claude import project_folder_name
from ..cli_accounts import FIRST
from ..cli_token_usage import _account_roots, _walk
from ..session_import import _READERS, _environ, _is_rollout
from .client import T3Client, T3InvalidError, T3NotFoundError, T3UnsupportedError

# Says whether the engine's chat continues the CLI session of the old messages.
HISTORY_FILE = "engine-history.json"
_CONTEXT_MESSAGES = 12
_CONTEXT_CHARS = 1_500
_MAX_TITLE = 200
# A model reads a tag with other letters or spaces as the same tag.
_TAG = re.compile(r"<(?=\s*/?\s*earlier_conversation)", re.IGNORECASE)
# The longest id that the chat table holds. A chat that T3 imported has a longer one.
MAX_CHAT_ID = 36
# The engine answers ``unsupported`` until it checked an agent after its start.
_RETRY_SECONDS = (1, 2, 4)


@dataclass(frozen=True)
class OldChat:
    """What Skynet stored for a chat that the engine does not have yet.

    Attributes:
        title: The chat's title.
        pinned: Whether the user pinned it.
        folder: The project folder, or ``None`` for a chat with no local folder.
        workspace: The engine's ``Workspace`` of the chat's worktree, or ``None`` for the project folder.
        session_id: The CLI session that the engine can continue, or ``None`` for a new session.
        context: The text of the newest messages, for a new session; empty for a chat with no messages.
    """

    title: str
    pinned: bool
    folder: str | None
    workspace: dict[str, Any] | None
    session_id: str | None
    context: str


def session_exists(provider: str, account: str, folder: Path, session_id: str) -> bool:
    """Tell whether a CLI still has the file of a session.

    Args:
        provider: The CLI's provider id.
        account: The account id.
        folder: The folder that the session ran in.
        session_id: The session.

    Returns:
        True when the file is there, and for a CLI whose sessions the engine checks itself.
    """
    if provider not in _READERS:
        return True
    roots = _account_roots(_READERS[provider], _environ(provider), Path.home(), account)
    if provider == "claude-code":
        name = project_folder_name(folder)
        return any((root / name / f"{session_id}.jsonl").is_file() for root in roots)
    ends = (f"{session_id}.jsonl", f"{session_id}.jsonl.zst")
    return any(
        name.endswith(ends) and (provider == "pi" or _is_rollout(name))
        for root in roots
        # Codex cannot resume an archived thread.
        if root.name != "archived_sessions"
        for name in (path.name for path, _ in _walk(root, lambda name: name.endswith(ends), 0))
    )


def _usable_session(chat_id: str, provider: str, account: str, folder: Path) -> str | None:
    """Find the CLI session that a plain resume can continue.

    Args:
        chat_id: The chat.
        provider: The provider id of the new message's CLI.
        account: The account id of the new message.
        folder: The folder that the chat works in.

    Returns:
        The session, or ``None`` when there is none or it does not match the messages that the chat shows.
    """
    start = read_session_start(local_workspace(chat_id) / CLI_SESSION_FILE, provider, folder, account)
    # The engine only resumes. It cannot first drop the turns of a waiting fork or rewind, as the old path does.
    if (
        start.resume_id is None
        or start.fork_rollback is not None
        or start.rewound_to is not None
        or start.owes_history
        or not folder.is_dir()
        or not session_exists(provider, account, folder, start.resume_id)
    ):
        return None
    return start.resume_id


def _workspace(session: Session, chat_id: str) -> dict[str, Any] | None:
    """Give the engine's ``Workspace`` of a chat's worktree.

    Args:
        session: Active SQLAlchemy session.
        chat_id: The chat.

    Returns:
        The workspace, or ``None`` for a chat in its project folder.
    """
    row = chat_worktrees.get(session, chat_id)
    if row is None:
        return None
    if row.worktree_path and Path(row.worktree_path).is_dir():
        branch = {"branch": row.branch} if row.branch else {}
        return {"type": "existing-worktree", "path": row.worktree_path, **branch}
    # The folder is gone or was never made. The branch still has the commits of the chat.
    if row.worktree_path and row.branch:
        return {"type": "new-worktree", "baseRef": row.branch}
    if not row.base:
        return None
    return {"type": "new-worktree", "baseRef": row.base, **({"fromOrigin": True} if row.from_origin else {})}


def _context(session: Session, chat_id: str) -> str:
    """Write the newest messages of a chat as short text.

    Args:
        session: Active SQLAlchemy session.
        chat_id: The chat.

    Returns:
        The text, oldest message first; empty when the chat has no text.
    """
    rows = session.execute(
        select(AgentMessageModel.role, AgentMessageModel.content)
        .where(
            AgentMessageModel.conversation_id == chat_id,
            AgentMessageModel.content != "",
            AgentMessageModel.content != WAKE_MARK,
        )
        .order_by(AgentMessageModel.id.desc())
        .limit(_CONTEXT_MESSAGES)
    ).all()
    return "\n\n".join(
        f"{'User' if role == 'user' else 'Assistant'}: "
        f"{content if len(content) <= _CONTEXT_CHARS else content[:_CONTEXT_CHARS] + ' […]'}"
        for role, content in reversed(rows)
    )


def old_chat(session: Session, username: str, chat_id: str, provider: str, account: str = FIRST) -> OldChat | None:
    """Read what Skynet stored for a chat, before the engine makes the chat.

    Args:
        session: Active SQLAlchemy session.
        username: The signed-in user.
        chat_id: The chat.
        provider: Skynet's provider id of the new message's CLI, for example ``claude-code``.
        account: Skynet's account id of the new message.

    Returns:
        The stored chat, or ``None`` when the user has no such chat.
    """
    chat = session.get(AgentConversationModel, chat_id)
    if chat is None or chat.username != username:
        return None
    folder = chat_worktrees.work_folder(session, chat)
    workspace = _workspace(session, chat_id)
    session_id = None
    if folder and (workspace is None or workspace["type"] == "existing-worktree"):
        session_id = _usable_session(chat_id, provider, account, Path(folder))
    return OldChat(
        title=chat.title,
        pinned=bool(chat.pinned),
        folder=chat.repo_path if chat.repo_provider == "local" else None,
        workspace=workspace,
        session_id=session_id,
        context=_context(session, chat_id),
    )


def first_message(old: OldChat, text: str) -> str:
    """Put the earlier messages in front of the first message of a new session.

    Args:
        old: The stored chat.
        text: The user's message.

    Returns:
        The message to send.
    """
    if not old.context:
        return text
    # A copy of the tag in an old message would make the rest of the old messages the user's text.
    context = _TAG.sub("&lt;", old.context)
    return (
        "<earlier_conversation>\nThis chat started before this session. These are its newest messages, for context.\n\n"
        f"{context}\n</earlier_conversation>\n\n{text}"
    )


async def create_chat(client: T3Client, chat_id: str, chat: Mapping[str, Any], old: OldChat | None) -> bool:
    """Make the engine's chat, and continue the CLI session of an old chat when that is possible.

    Args:
        client: The engine's client.
        chat_id: The chat.
        chat: The engine's ``CreateChatInput`` without ``resume``.
        old: The stored chat, or ``None`` for a new one.

    Returns:
        True when the session has the earlier messages. When False, send :func:`first_message`.

    Raises:
        T3EngineError: The engine cannot make the chat.
    """
    resumed = False
    if old is not None and old.session_id is not None:
        resumed = await _resume(client, {**chat, "resume": {"sessionId": old.session_id}})
    if not resumed:
        await client.call("threads", "create", dict(chat))
    if old is None:
        return True
    if old.context:
        path = local_workspace(chat_id) / HISTORY_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"resumed": resumed}), encoding="utf-8")
    if old.pinned:
        await client.call("threads", "setPinned", chat_id, True)
    return resumed or not old.context


async def _resume(client: T3Client, chat: Mapping[str, Any]) -> bool:
    """Try to make a chat that continues a CLI session.

    Args:
        client: The engine's client.
        chat: The engine's ``CreateChatInput`` with ``resume``.

    Returns:
        False when the engine refuses the session. Then it made no chat.
    """
    for wait in (*_RETRY_SECONDS, None):
        try:
            await client.call("threads", "create", dict(chat))
        except T3UnsupportedError:
            if wait is None:
                return False
            await asyncio.sleep(wait)
        except (T3NotFoundError, T3InvalidError):
            return False
        else:
            return True
    return False


def was_resumed(chat_id: str) -> bool | None:
    """Tell whether the engine's chat continues the CLI session of the chat's old messages.

    Args:
        chat_id: The chat.

    Returns:
        The answer, or ``None`` for a chat with no old messages.
    """
    resumed = (read_cli_file(local_workspace(chat_id) / HISTORY_FILE) or {}).get("resumed")
    return resumed if isinstance(resumed, bool) else None


def link_chats(session: Session, username: str, chats: Iterable[Mapping[str, Any]]) -> int:
    """Add a row for each chat of the engine that has none.

    Skynet's own data of a chat (the read mark, open tabs, schedules) needs the row. The title, times
    and state of the row are only a copy; the engine's are the truth.

    Args:
        session: Active SQLAlchemy session; the caller commits it.
        username: The signed-in user.
        chats: The engine's ``ChatSummary`` objects.

    Returns:
        The number of new rows.
    """
    # A chat that T3 imported has its own kind of id, which the table cannot hold. A side chat is a part of its chat.
    missing = {chat["id"]: chat for chat in chats if len(chat["id"]) <= MAX_CHAT_ID and not chat.get("sideChat")}
    if not missing:
        return 0
    known = session.scalars(select(AgentConversationModel.id).where(AgentConversationModel.id.in_(missing)))
    for chat_id in known.all():
        del missing[chat_id]
    for chat_id, chat in missing.items():
        updated_at = datetime.fromisoformat(chat["updatedAt"])
        session.add(
            AgentConversationModel(
                id=chat_id,
                username=username,
                title=chat["title"][:_MAX_TITLE],
                pinned=chat["pinned"],
                repo_provider="local",
                repo_path=chat["folder"],
                created_at=datetime.fromisoformat(chat["createdAt"]),
                updated_at=updated_at,
                last_seen_at=updated_at,
            )
        )
    return len(missing)
