"""Remove what Skynet itself made for local chats that are gone: worktrees and file checkpoints.

Ported from T3 Code (``storageCleanup.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.

It is off until the user turns it on. It removes only two things:

* the worktree of a deleted chat, when Git lists it, it is on a branch and clean, and no other chat uses
  it. The branch stays, and so does everything outside Skynet's worktree folders;
* the checkpoint refs of a deleted chat, below ``refs/skynet/checkpoints``.

Another installation of the app can keep refs in the same repository. So a ref goes away only for a chat that
this database held before: one with a worktree record, or one that an earlier run noted in its own file.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..config import settings
from ..safe_paths import replace_file
from ..storage.models import AgentConversationModel, ChatWorktreeModel
from . import chat_checkpoints, chat_worktrees, pasted_secrets, worktrees
from .picked_folders import is_picked
from .worktrees import WorktreeError

logger = logging.getLogger(__name__)

SETTINGS_FILE = "storage-cleanup.json"
KNOWN_FILE = "storage-cleanup-chats.json"
START_SECONDS = 60.0
INTERVAL_SECONDS = 60 * 60.0
# A new worktree can exist before its chat does.
GRACE = timedelta(hours=1)
# One run at a time: the timer's and the user's.
_run_lock = threading.Lock()


class Kept(TypedDict):
    """A worktree that stays, and the code of the reason."""

    path: str
    reason: str


class Report(TypedDict):
    """The worktrees that one run removed, and the ones that it had to keep."""

    worktrees: list[str]
    kept: list[Kept]


def _read(name: str) -> dict[str, Any]:
    """Read one of this module's files.

    Args:
        name: The file in the app's local state folder.

    Returns:
        Its content; empty for a missing or damaged file.
    """
    try:
        data = json.loads((Path(settings.local_state_dir) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(name: str, data: dict[str, Any]) -> None:
    """Replace one of this module's files at once.

    Args:
        name: The file in the app's local state folder.
        data: The whole content.
    """
    path = Path(settings.local_state_dir) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f".{name}.{uuid4().hex}")
    try:
        draft.write_text(json.dumps(data), encoding="utf-8")
        replace_file(draft, path)
    finally:
        draft.unlink(missing_ok=True)


def is_enabled() -> bool:
    """Tell whether the cleanup runs by itself.

    Returns:
        True only after the user turned it on.
    """
    return _read(SETTINGS_FILE).get("enabled") is True


def set_enabled(enabled: bool) -> None:
    """Store whether the cleanup runs by itself.

    Args:
        enabled: The user's choice.
    """
    _write(SETTINGS_FILE, {"enabled": enabled})


def _remove_worktree(session: Session, record: ChatWorktreeModel) -> str | None:
    """Remove the worktree of a deleted chat, when nothing can be lost.

    Args:
        session: Active SQLAlchemy session.
        record: The chat's worktree record; its folder exists.

    Returns:
        Why it stays, or ``None`` when it is gone.
    """
    path = record.worktree_path or ""
    with worktrees.lock(record.project_path), worktrees.lock(path):
        # Asked inside the locks, where no other chat can take the worktree.
        if not worktrees.is_managed(path):
            return "not_managed"
        real = os.path.realpath(path)
        try:
            if chat_worktrees.in_use(session, record.conversation_id, path):
                return "in_use"
            listed = [tree for tree in worktrees.reusable(record.project_path) if os.path.realpath(tree.path) == real]
            if not listed:
                return "not_managed"
            # Nothing else names the commits of a detached worktree, so they would be lost with it.
            if listed[0].branch is None:
                return "no_branch"
            worktrees.remove(record.project_path, path, force=False)
        except WorktreeError as error:
            return "dirty" if error.code == "agent.worktree.dirty" else "failed"
        session.delete(record)
        session.commit()
    return None


def _drop_checkpoints(folder: str, conversation_id: str) -> bool:
    """Remove a deleted chat's checkpoint refs.

    Args:
        folder: The chat's project folder.
        conversation_id: The chat.

    Returns:
        Whether nothing of them is left to remove.
    """
    if not Path(folder).is_dir():
        return True
    if not is_picked(folder, settings.local_state_dir):
        return False
    try:
        asyncio.run(chat_checkpoints.delete(Path(folder), conversation_id))
    except (OSError, chat_checkpoints.CheckpointError):
        logger.warning("Could not remove the file checkpoints of a deleted chat", exc_info=True)
        return False
    return True


def run(engine: Engine) -> Report:
    """Remove the clean worktrees and the checkpoints of deleted chats. Blocking.

    Args:
        engine: The chat database.

    Returns:
        What it removed and what it kept.
    """
    report: Report = {"worktrees": [], "kept": []}
    if not settings.local_mode or not settings.local_state_dir:
        return report
    # Without the password. Another database's chats must never look deleted.
    database = hashlib.sha256(engine.url.render_as_string(hide_password=True).encode()).hexdigest()
    with _run_lock, Session(engine) as session:
        noted = _read(KNOWN_FILE)
        known = noted.get(database)
        known = (
            {key: value for key, value in known.items() if isinstance(value, str)} if isinstance(known, dict) else {}
        )
        chats = {
            chat_id: folder
            for chat_id, provider, folder in session.execute(
                select(
                    AgentConversationModel.id, AgentConversationModel.repo_provider, AgentConversationModel.repo_path
                )
            )
            if provider == "local" and folder
        }
        existing = set(session.scalars(select(AgentConversationModel.id)))
        gone = {chat_id: folder for chat_id, folder in known.items() if chat_id not in existing}
        if chat_worktrees.is_available(session):
            for record in list(session.scalars(select(ChatWorktreeModel))):
                created = record.created_at if record.created_at.tzinfo else record.created_at.replace(tzinfo=UTC)
                if record.conversation_id in existing or datetime.now(UTC) - created < GRACE:
                    continue
                gone.setdefault(record.conversation_id, record.project_path)
                path = record.worktree_path
                if not path or worktrees.is_removed(path):
                    continue
                reason = _remove_worktree(session, record)
                if reason is None:
                    report["worktrees"].append(path)
                else:
                    report["kept"].append({"path": path, "reason": reason})
        for chat_id, folder in gone.items():
            if _drop_checkpoints(folder, chat_id):
                known.pop(chat_id, None)
        _write(KNOWN_FILE, {**noted, database: {**known, **chats}})
    return report


class StorageCleanupTimer:
    """Background thread that cleans up at the start and every hour, while the user's switch is on."""

    def __init__(self, engine: Engine) -> None:
        """Bind the timer.

        Args:
            engine: The local database.
        """
        self._engine = engine
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, name="storage-cleanup", daemon=True)

    def start(self) -> None:
        """Start the thread."""
        self._thread.start()

    def stop(self) -> None:
        """Stop the thread. A run that a stop cuts continues at the next start."""
        self._stop_event.set()
        self._thread.join(timeout=2.0)

    def _run(self) -> None:
        """Clean up until stopped."""
        wait = START_SECONDS
        while not self._stop_event.wait(wait):
            wait = INTERVAL_SECONDS
            try:
                # The app made these files for one day only, so this needs no switch.
                pasted_secrets.sweep()
                if is_enabled():
                    run(self._engine)
            except Exception:
                logger.exception("The storage cleanup failed")
