"""Make chats from the sessions that the user's own CLIs keep for a folder. [INTERNAL]

``GET /local/cli-sessions?path=`` lists the sessions of Claude Code, Codex and Pi for a folder that
the user picked. With ``&provider=`` it starts that one ACP CLI and lists its sessions.
``POST /local/cli-sessions/import`` makes one chat from each picked session. The chat holds the
messages and the CLI's own session id, so the next message with that CLI continues the same session. ``GET /local/cli-sessions/history/{id}`` says whether a chat of the engine continues the
session of its old messages, and ``POST /local/cli-sessions/links`` adds a row for each chat that only
the engine has. All exist only in local mode, and none changes a file of a CLI.
"""

from __future__ import annotations

import json
import shutil
import threading
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...local import cli_accounts
from ...local.chat_providers import acp_registry, registry
from ...local.chat_providers.acp import AcpError
from ...local.session_import import MAX_SESSIONS, CliSession, list_acp_sessions, list_sessions
from ...local.t3 import history
from ...local.t3.client import T3EngineError
from ...local.t3.engine import get_engine
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.cli_turn import CLI_SESSION_FILE, cli_session_key, read_cli_file
from ...storage.models import AgentConversationModel, AgentMessageModel
from ..auth import AuthenticatedUser, get_authenticated_user
from .agent_history import MAX_TITLE, ConversationWorkspace, bind_workspace
from .connectors import LOCAL_FOLDER_PATH_MAX, local_folder
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# The chat can leave the session later, for example for another CLI. This file still says where the chat came from.
IMPORT_FILE = "imported-session.json"
_MAX_MODEL = 128
# Two clicks at the same time must not make two chats from one session.
_import_lock = threading.Lock()


# One session that the user picked in the list.
class SessionPick(BaseModel):
    provider: str = Field(max_length=128)
    account: str = Field(max_length=64)
    id: str = Field(max_length=1024)


# The picked sessions of one folder.
class SessionImportRequest(BaseModel):
    path: str = Field(max_length=LOCAL_FOLDER_PATH_MAX)
    sessions: list[SessionPick] = Field(min_length=1, max_length=3 * MAX_SESSIONS)


def _known_sessions() -> set[tuple[str, str]]:
    """List the CLI sessions that Skynet's chats and their helpers use or came from.

    Returns:
        ``(provider, resume id)`` of each session.
    """
    chats = local_workspace("chat").parent
    known = set()
    for pattern in (f"*/{CLI_SESSION_FILE}", f"*/helpers/*/{CLI_SESSION_FILE}", f"*/{IMPORT_FILE}"):
        for path in chats.glob(pattern):
            state = read_cli_file(path) or {}
            known.add((str(state.get("provider")), str(state.get("resume_id"))))
    return known


def _acp_sessions(provider: str, folder: Path, only: set[tuple[str, str, str]] | None = None) -> list[CliSession]:
    """List the sessions of one ACP CLI from a route that runs in a worker thread.

    Args:
        provider: The CLI.
        folder: The project folder.
        only: The sessions to read, or ``None`` to list all without their messages.

    Returns:
        The sessions.

    Raises:
        HTTPException: 502 when the CLI does not start, or cannot list or load its sessions.
    """
    try:
        return from_thread.run(partial(list_acp_sessions, provider, folder, _known_sessions(), only=only))
    except (AcpError, acp_registry.RegistryError, OSError, TimeoutError) as error:
        name = registry.PROVIDERS[provider].label
        raise HTTPException(status_code=502, detail=f"{name} could not give its sessions.") from error


def _add_chat(db: Session, username: str, folder: Path, session: CliSession) -> str:
    """Add the chat of a session to an open transaction, and write the chat's session files.

    Args:
        db: The transaction; the caller commits it.
        username: The chat's owner.
        folder: The project folder.
        session: The session.

    Returns:
        The chat's id.
    """
    row = AgentConversationModel(
        id=str(uuid4()),
        username=username,
        title=session.title[:MAX_TITLE],
        pinned=False,
        archived_at=None,
        created_at=session.messages[0].at,
        updated_at=session.updated_at,
        last_seen_at=datetime.now(UTC),
    )
    bind_workspace(row, ConversationWorkspace(repo_provider="local", repo_path=str(folder)))
    db.add(row)
    db.flush()
    model = f"{session.provider}/{session.model}" if session.model else None
    if model is not None and len(model) > _MAX_MODEL:
        model = None
    db.add_all(
        AgentMessageModel(
            conversation_id=row.id,
            role=message.role,
            content=message.text,
            model=model if message.role == "assistant" else None,
            created_at=message.at,
        )
        for message in session.messages
    )
    db.flush()
    chat_folder = local_workspace(row.id)
    state = {**cli_session_key(session.provider, folder, session.account), "resume_id": session.resume_id}
    try:
        chat_folder.mkdir(parents=True)
        for name in (IMPORT_FILE, CLI_SESSION_FILE):
            (chat_folder / name).write_text(json.dumps(state), encoding="utf-8")
        cli_accounts.remember(session.provider, session.account, chat_folder)
    except Exception:
        shutil.rmtree(chat_folder, ignore_errors=True)
        raise
    return row.id


def _link_chats(engine: Any, username: str, chats: list[dict[str, Any]]) -> int:
    """Store a row for each chat that only the local engine has.

    Args:
        engine: The database engine.
        username: The signed-in user.
        chats: The engine's chats.

    Returns:
        The number of new rows.
    """
    with _import_lock, Session(engine) as db:
        added = history.link_chats(db, username, chats)
        db.commit()
    return added


def create_local_session_import_router(*, job_store: Any) -> APIRouter:
    """Build the router that lists and imports the sessions of the local CLIs.

    Args:
        job_store: The store whose database holds the chats.

    Returns:
        The router.
    """
    router = APIRouter()

    @router.get("/local/cli-sessions", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def list_cli_sessions(
        user: AuthenticatedUserDep,
        path: Annotated[str, Query(max_length=LOCAL_FOLDER_PATH_MAX)],
        provider: Annotated[str | None, Query(max_length=128)] = None,
    ) -> dict[str, Any]:
        """List the sessions of a folder that are not chats yet.

        Args:
            user: The signed-in user.
            path: The folder.
            provider: The one ACP CLI to start and ask, or ``None`` for the CLIs whose files Skynet reads.

        Returns:
            The sessions, newest first, without their messages. An ACP CLI gives no message count, so it is 0.

        Raises:
            HTTPException: 502 when the ACP CLI cannot list its sessions.
        """
        folder = local_folder(path)
        sessions = _acp_sessions(provider, folder) if provider else list_sessions(folder, _known_sessions())
        return {
            "sessions": [
                {
                    "provider": session.provider,
                    "account": session.account,
                    "id": session.id,
                    "title": session.title,
                    "updated_at": session.updated_at.isoformat(),
                    "message_count": session.message_count,
                }
                for session in sessions
            ]
        }

    @router.post("/local/cli-sessions/import", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def import_cli_sessions(user: AuthenticatedUserDep, req: SessionImportRequest) -> dict[str, Any]:
        """Make a chat from each picked session.

        The server finds the sessions again, so a request can name only what the list can show.

        Args:
            user: The signed-in user.
            req: The folder and the picked sessions.

        Returns:
            ``imported``: the ids of the new chats. A session that is gone or is a chat already gives none.

        Raises:
            HTTPException: 502 when a picked ACP CLI cannot load its sessions. Then no chat is made.
        """
        folder = local_folder(req.path)
        picks = {(pick.provider, pick.account, pick.id) for pick in req.sessions}
        added: list[str] = []
        with _import_lock:
            sessions = list_sessions(folder, _known_sessions(), only=picks)
            for provider in sorted({pick.provider for pick in req.sessions}):
                if provider.startswith(acp_registry.PROVIDER_ID_PREFIX):
                    sessions += _acp_sessions(provider, folder, picks)
            try:
                with Session(job_store.engine) as db:
                    for session in sessions:
                        # One by one, so a failure still knows the chats whose folders it must remove.
                        added.append(_add_chat(db, user.username, folder, session))  # noqa: PERF401
                    db.commit()
            except Exception:
                for chat_id in added:
                    shutil.rmtree(local_workspace(chat_id), ignore_errors=True)
                raise
        return {"imported": added}

    @router.get(
        "/local/cli-sessions/history/{conversation_id}",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    def read_old_history(user: AuthenticatedUserDep, conversation_id: str) -> dict[str, Any]:
        """Tell whether the engine's chat continues the CLI session of its old messages.

        Args:
            user: The signed-in user.
            conversation_id: The chat.

        Returns:
            ``resumed``: null for a chat with no old messages, or that is not the user's.
        """
        with Session(job_store.engine) as db:
            row = db.get(AgentConversationModel, conversation_id)
            own = row is not None and row.username == user.username
        return {"resumed": history.was_resumed(conversation_id) if own else None}

    @router.post("/local/cli-sessions/links", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def link_engine_chats(user: AuthenticatedUserDep) -> dict[str, int]:
        """Add a row for each chat of the engine that has none.

        Args:
            user: The signed-in user.

        Returns:
            ``added``: how many rows are new.

        Raises:
            HTTPException: 503 when the engine does not answer.
        """
        try:
            chats = await get_engine().client().call("threads", "list")
        except T3EngineError as error:
            raise HTTPException(status_code=503, detail=error.message) from error
        return {"added": await run_in_threadpool(_link_chats, job_store.engine, user.username, chats)}

    return router
