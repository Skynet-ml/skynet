"""Make chats from the sessions that the user's own CLIs keep for a folder. [INTERNAL]

``GET /local/cli-sessions?path=`` lists the sessions of Claude Code, Codex and Pi for a folder that
the user picked. With ``&provider=`` it starts that one ACP CLI and lists its sessions.
``POST /local/cli-sessions/import`` makes one chat from each picked session. The chat holds the
messages and the CLI's own session id, so the next message with that CLI continues the same session.

The chat engine lists and imports the sessions of an ACP CLI, and its chats live only in the engine.
Skynet does it alone when the engine is off or cannot ask that CLI. Skynet also imports Claude Code,
Codex and Pi, because the engine takes only all sessions of a folder and the user picks single ones.

``GET /local/cli-sessions/history/{id}`` says whether a chat of the engine continues the session of its
old messages, and ``POST /local/cli-sessions/links`` adds a row for each chat that only the engine has. All exist only in local mode, and none changes a file of a CLI.

``POST /local/cli-sessions/delete`` asks an ACP CLI, through the engine, to delete one of its own sessions.
"""

from __future__ import annotations

import json
import shutil
import threading
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePath
from typing import Annotated, Any
from uuid import uuid4

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...local import cli_accounts, wsl_engine
from ...local.chat_providers import acp_registry, registry
from ...local.chat_providers.acp import AcpError
from ...local.cli_accounts import FIRST
from ...local.session_import import MAX_SESSIONS, CliSession, list_acp_sessions, list_sessions
from ...local.t3 import accounts, history
from ...local.t3.client import T3EngineError
from ...local.t3.engine import get_engine
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.cli_turn import CLI_SESSION_FILE, cli_session_key, read_cli_file
from ...storage.models import AgentConversationModel, AgentMessageModel
from ..auth import AuthenticatedUser, get_authenticated_user
from .agent_history import MAX_TITLE, ConversationWorkspace, bind_workspace
from .connectors import LOCAL_FOLDER_PATH_MAX, engine_folder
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


# The one session to delete.
class SessionDeleteRequest(BaseModel):
    path: str = Field(max_length=LOCAL_FOLDER_PATH_MAX)
    session: SessionPick


def _ask_engine(method: str, *args: Any) -> Any:
    """Call the engine's import API from a route that runs in a worker thread.

    Args:
        method: The method.
        *args: Its arguments.

    Returns:
        The answer.

    Raises:
        T3EngineError: The engine is off or refuses.
    """

    async def ask() -> Any:
        """Call the engine on the event loop that owns its client.

        Returns:
            The answer.
        """
        return await get_engine().client().call("import", method, *args)

    return from_thread.run(ask)


def _engine_used(folder: PurePath) -> set[str]:
    """List the CLI sessions that the engine's chats of a folder use.

    Args:
        folder: The project folder.

    Returns:
        The CLIs' own session ids; none when the engine does not answer.
    """
    try:
        return set(_ask_engine("used", str(folder)))
    except T3EngineError:
        return set()


def _engine_sessions(provider: str, folder: PurePath) -> dict[str, CliSession] | None:
    """List the sessions of one ACP CLI through the engine.

    Args:
        provider: The CLI.
        folder: The project folder.

    Returns:
        The sessions without their messages, newest first, by the id that the engine imports them with.
        ``None`` when the engine is off or cannot list this CLI's sessions.
    """
    account = accounts.engine_account(provider)
    try:
        entries = _ask_engine("scan", {"folder": str(folder), "account": account})
    except T3EngineError:
        return None
    if any(entry.get("error") for entry in entries):
        return None
    known = _known_sessions()
    found = {}
    for entry in entries:
        session_id = entry["id"].removeprefix(f"{account}:")
        if (provider, session_id) in known:
            continue
        try:
            updated_at = datetime.fromisoformat(entry["updatedAt"])
        except ValueError:
            updated_at = datetime.now(UTC)
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        found[entry["id"]] = CliSession(
            provider,
            FIRST,
            session_id,
            session_id,
            entry["title"][:MAX_TITLE],
            None,
            updated_at,
            0,
            [],
            entry.get("canDelete") is True,
        )
    newest = sorted(found.items(), key=lambda item: item[1].updated_at, reverse=True)
    return dict(newest[:MAX_SESSIONS])


def _import_in_engine(entry_ids: list[str]) -> list[str]:
    """Let the engine make a chat from each picked session of its last scan.

    Args:
        entry_ids: The ids from the scan.

    Returns:
        The ids of the new chats.

    Raises:
        HTTPException: 502 when no session became a chat.
    """
    if not entry_ids:
        return []
    try:
        results = _ask_engine("import", entry_ids)
    except T3EngineError as error:
        raise HTTPException(status_code=502, detail=error.message) from error
    chats = [result["chatId"] for result in results if result["chatId"]]
    if not chats:
        raise HTTPException(status_code=502, detail=results[0]["error"])
    return chats


def _file_sessions(folder: PurePath, only: set[tuple[str, str, str]] | None = None) -> list[CliSession]:
    """List the sessions whose files Skynet reads and that no chat uses, of Skynet or of the engine.

    Args:
        folder: The project folder.
        only: The sessions to read, or ``None`` to list all without their messages.

    Returns:
        The sessions. None with the engine in WSL: the files are in the Linux system, and the engine takes only all
        sessions of a folder.
    """
    if wsl_engine.is_on():
        return []
    used = _engine_used(folder)
    sessions = list_sessions(Path(folder), _known_sessions(), only=only)
    return [session for session in sessions if not used & {session.id, session.resume_id}]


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


def _no_sessions(provider: str) -> HTTPException:
    """Build the error for an ACP CLI that did not give its sessions.

    Args:
        provider: The CLI.

    Returns:
        The error, without the internal reason.
    """
    # The id comes from the request, so it can name no agent.
    known = registry.PROVIDERS.get(provider)
    name = known.label if known else provider
    return HTTPException(status_code=502, detail=f"{name} could not give its sessions.")


def _acp_sessions(provider: str, folder: PurePath, only: set[tuple[str, str, str]] | None = None) -> list[CliSession]:
    """List the sessions of one ACP CLI from a route that runs in a worker thread.

    Args:
        provider: The CLI.
        folder: The project folder.
        only: The sessions to read, or ``None`` to list all without their messages.

    Returns:
        The sessions.

    Raises:
        HTTPException: 502 when the CLI does not start, or cannot list or load its sessions. Also with the engine in
            WSL: only the engine can start the CLI there, and it did not give the list. Also for an agent that is
            off or not installed: the reader would install and start it, which only the user may do.
    """
    if wsl_engine.is_on() or not registry.starts_without_install(provider):
        raise _no_sessions(provider)
    used = {(provider, session_id) for session_id in _engine_used(folder)}
    try:
        return from_thread.run(partial(list_acp_sessions, provider, Path(folder), _known_sessions() | used, only=only))
    except (AcpError, acp_registry.RegistryError, OSError, TimeoutError) as error:
        raise _no_sessions(provider) from error


def _add_chat(db: Session, username: str, folder: PurePath, session: CliSession) -> str:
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
            ``whole_folder_only``: true when Claude Code, Codex and Pi cannot give single sessions.

        Raises:
            HTTPException: 502 when the ACP CLI cannot list its sessions.
        """
        folder = engine_folder(path)
        if provider is None:
            sessions = _file_sessions(folder)
        elif not provider.startswith(acp_registry.PROVIDER_ID_PREFIX):
            sessions = []
        elif (listed := _engine_sessions(provider, folder)) is not None:
            sessions = list(listed.values())
        else:
            sessions = _acp_sessions(provider, folder)
        return {
            "whole_folder_only": wsl_engine.is_on(),
            "sessions": [
                {
                    "provider": session.provider,
                    "account": session.account,
                    "id": session.id,
                    "title": session.title,
                    "updated_at": session.updated_at.isoformat(),
                    "message_count": session.message_count,
                    "can_delete": session.can_delete,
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
                The engine imports last. Its failure gives 502 only when there is no other new chat.
        """
        folder = engine_folder(req.path)
        picks = {(pick.provider, pick.account, pick.id) for pick in req.sessions}
        added: list[str] = []
        in_engine: list[str] = []
        with _import_lock:
            sessions = _file_sessions(folder, picks)
            for provider in sorted({pick.provider for pick in req.sessions}):
                if not provider.startswith(acp_registry.PROVIDER_ID_PREFIX):
                    continue
                listed = _engine_sessions(provider, folder)
                if listed is None:
                    sessions += _acp_sessions(provider, folder, picks)
                else:
                    in_engine += [key for key, each in listed.items() if (provider, FIRST, each.id) in picks]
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
            try:
                added += _import_in_engine(in_engine)
            except HTTPException:
                # The chats of the other CLIs exist already, so the answer names them.
                if not added:
                    raise
        return {"imported": added}

    @router.post("/local/cli-sessions/delete", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def delete_cli_session(user: AuthenticatedUserDep, req: SessionDeleteRequest) -> dict[str, bool]:
        """Delete one session in the store of its ACP CLI. It cannot be undone.

        Args:
            user: The signed-in user.
            req: The folder and the session.

        Returns:
            ``deleted``: true.

        Raises:
            HTTPException: 404 for a session that is gone, that a chat uses or that its CLI cannot delete, and
                502 when the CLI does not delete it.
        """
        folder = engine_folder(req.path)
        pick = req.session
        with _import_lock:
            is_acp = pick.provider.startswith(acp_registry.PROVIDER_ID_PREFIX)
            listed = (_engine_sessions(pick.provider, folder) if is_acp else None) or {}
            entry_id = next(
                (
                    key
                    for key, each in listed.items()
                    if each.can_delete and (each.account, each.id) == (pick.account, pick.id)
                ),
                None,
            )
            if entry_id is None:
                raise HTTPException(status_code=404, detail="The session is gone, or its CLI cannot delete it.")
            try:
                _ask_engine("delete", entry_id)
            except T3EngineError as error:
                raise HTTPException(status_code=502, detail=error.message) from error
        return {"deleted": True}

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
