"""Find the files that changed in a chat's folder while one of its turns worked (SKY-1731). [INTERNAL]

A command that edits a file reports nothing. So the Git state of the folder is read before and after a turn, and the
difference goes into the metadata of the turn's message: relative paths and what happened, never content. Nobody can
tell from it who changed a file. It can also be the person, another program or another chat.

A turn with no such entry was not compared: the folder has no Git repository of its own, a look was too slow, there
were too many changes, or the app stopped in the middle.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ...api.routers.agent_history import FOLDER_CHANGES_KEY
from ...storage.models import AgentMessageModel
from .. import git_actions
from ..git_actions import FileState, FolderState
from .handlers.git import _top
from .private_files import is_private_file
from .turns import LOOK_SECONDS, LiveTurn


@dataclass(frozen=True)
class TurnFile:
    """What the compared turns did to one file, from the first of them to the last."""

    change: str
    # The file was private in one of the turns, whatever the rules say now.
    hidden: bool


def look(engine: Engine, turn: LiveTurn, folder: str, approved: str) -> Callable[[], None] | None:
    """Read the state of a chat's folder before a turn. It runs in a worker thread.

    Args:
        engine: The local database.
        turn: The turn.
        folder: The folder of the chat.
        approved: The real path of the approved folder that holds it.

    Returns:
        The function that compares and stores after the turn, or ``None`` for a turn with no stored message.

    Raises:
        GitActionError: The folder has no repository that can be read in time.
        LimitError: The folder is not below the approved folder any more.
    """
    if not turn.log_id.isdecimal():
        return None
    place = Path(os.path.realpath(folder))
    with git_actions.finished_by(time.monotonic() + LOOK_SECONDS):
        before = git_actions.read_state(_top(approved, folder))

    def compare() -> None:
        """Read the state again, and store the difference on the message of the turn."""
        end = time.monotonic() + LOOK_SECONDS
        with git_actions.finished_by(end):
            if Path(os.path.realpath(folder)) != place or _top(approved, folder) != before.root:
                return
            files = _changed_files(before, git_actions.read_state(before.root), place)
        if len(files) > git_actions.MAX_STATUS_FILES or time.monotonic() > end:
            return
        with Session(engine) as session, session.begin():
            message = session.get(AgentMessageModel, int(turn.log_id), with_for_update=True)
            if message is not None:
                message.router_metadata = {**(message.router_metadata or {}), FOLDER_CHANGES_KEY: files}

    return compare


def _changed_files(before: FolderState, after: FolderState, folder: Path) -> list[dict[str, Any]]:
    """Compare the content of the files in a folder at two moments.

    Args:
        before: The first state of the repository.
        after: The second state.
        folder: The real path of the chat's folder, in the repository.

    Returns:
        ``path`` in the folder, ``change`` and ``hidden`` for each file that is different.
    """
    moved = before.commit != after.commit
    commits = git_actions.read_commit_changes(before.root, before.commit, after.commit) if moved else {}
    paths = [
        path for path in sorted({*before.files, *after.files, *commits}) if (before.root / path).is_relative_to(folder)
    ]
    # Git stops to list a file that is committed or ignored, and it is still on disk.
    known = {
        path: before.files[path].content if path in before.files else commits[path][0]
        for path in paths
        if path not in after.files and (path in before.files or commits[path][0])
    }
    now = {**after.files, **git_actions.read_files(before.root, known)}
    files = []
    for path in paths:
        change = _change(path, before, after, now.get(path), commits.get(path))
        # A submodule that is only out of the index has a second name, with a slash.
        if change is None or (path.endswith("/") and path[:-1] in paths):
            continue
        full = before.root / path
        name = full.relative_to(folder).as_posix()
        shown = name.encode("utf-8", "replace").decode()
        files.append(
            {
                "path": shown,
                "change": change,
                "hidden": shown != name or is_private_file(before.root, path.rstrip("/")),
            }
        )
    return files


def _change(
    path: str,
    before: FolderState,
    after: FolderState,
    last: FileState | None,
    commits: tuple[str | None, str | None] | None,
) -> str | None:
    """Tell what happened to one file on disk. What Git thinks of the file can change while the file does not.

    Args:
        path: The path in the repository.
        before: The first state of the repository.
        after: The second state.
        last: The file after the turn, or ``None`` for a new file that is only in the second commit.
        commits: The file in the two commits, if it is different there.

    Returns:
        The change, or ``None`` when there is none or when nobody can know it.

    Raises:
        GitActionError: ``file_refused`` when Skynet cannot read a file that something touched. Its content can be
            the same or not, so the turn counts as not compared.
    """
    if path in before.files and last is not None:
        old, new = before.files[path].content, last.content
        if old == new:
            return None
        if old and new and "unreadable" in (old.split(" ")[0], new.split(" ")[0]):
            raise git_actions.GitActionError("file_refused", "unreadable")
        return "added" if old is None else "deleted" if new is None else "modified"
    old, committed = commits or (last.committed if last else None, None)
    places = {path, f"{path}/", *(f"{folder}/" for folder in PurePosixPath(path).parents)}
    if old is None or places & before.sparse:
        # An ignored file, or one in a nested repository, can be older than the turn.
        gone = last.content is None if last else bool(places & after.sparse)
        return None if gone or places & before.unlisted else "added"
    if last is None or last.content is None:
        return "deleted"
    if last.content == old:
        return None
    if committed and path not in after.files and (not last.forms or last.content == committed):
        return "modified"
    if last.content.startswith("unreadable"):
        raise git_actions.GitActionError("file_refused", "unreadable")
    if commits is None and last.change == "modified":
        return "modified"
    if last.content.startswith("link") and not old.startswith("120000 "):
        return "modified"
    # The first look did not read this file, so only its form in the commit is known.
    return "modified" if last.forms and old not in last.forms else None


def read_turn_files(engine: Engine, chat_id: str) -> tuple[dict[str, TurnFile], bool]:
    """Read what the turns of a chat stored. The caller checks first that the chat is the user's.

    Args:
        engine: The local database.
        chat_id: The chat.

    Returns:
        The files by path, and whether each turn of the chat was compared. A turn that still works was not.
    """
    meta = AgentMessageModel.router_metadata
    with Session(engine) as session:
        rows = session.execute(
            select(meta[FOLDER_CHANGES_KEY], meta["steer"].as_boolean())
            .where(AgentMessageModel.conversation_id == chat_id, AgentMessageModel.role == "user")
            .order_by(AgentMessageModel.id)
        ).all()
    # A text that went into a running turn started none.
    turns = [files for files, is_steer in rows if not is_steer]
    compared = [files for files in turns if files is not None]
    return _joined(compared), bool(turns) and len(compared) == len(turns)


def _joined(turns: Iterable[list[dict[str, Any]]]) -> dict[str, TurnFile]:
    """Join the changes of all turns, so that each file has one.

    Args:
        turns: The stored files of each turn, oldest first.

    Returns:
        The files by path, without one that a turn made and a later turn deleted.
    """
    found: dict[str, tuple[bool, bool, bool]] = {}
    for file in (file for files in turns for file in files):
        existed, _, hidden = found.get(file["path"], (file["change"] != "added", True, False))
        found[file["path"]] = (existed, file["change"] != "deleted", hidden or file["hidden"])
    return {
        path: TurnFile("modified" if existed and exists else "deleted" if existed else "added", hidden)
        for path, (existed, exists, hidden) in found.items()
        if existed or exists
    }
