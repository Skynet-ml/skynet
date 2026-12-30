"""Measure the space that the desktop app's own data uses on this computer. It only reads.

A size is the space on the disk, not the length of the files. A clone of a file shares its blocks with the
original on some disks, and then both count.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import TypedDict

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..config import settings
from ..storage.models import ChatWorktreeModel
from . import worktrees

# The chat engine's database with its journal files, below the engine's data folder.
_ENGINE_DATABASE = [Path("userdata", f"statev2.sqlite{end}") for end in ("", "-wal", "-shm", "-journal")]
_BLOCK = 512


class StorageSizes(TypedDict):
    """The bytes of each part; None for a part that could not be measured. No byte counts twice."""

    worktrees: int
    engine_files: int
    app_files: int
    app_database: int | None


def folder_size(folder: Path, skip: Iterable[Path] = ()) -> int:
    """Add up the space of the files below a folder. It follows no link inside it.

    Args:
        folder: The folder; a missing one is empty.
        skip: The files and folders below it that do not count.

    Returns:
        The bytes. A file that disappears or cannot be read does not count.
    """
    skipped = {str(path) for path in skip}
    total = 0
    seen: set[tuple[int, int]] = set()
    pending = [str(folder)]
    while pending:
        with contextlib.suppress(OSError), os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.path in skipped:
                    continue
                with contextlib.suppress(OSError):
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                        continue
                    info = entry.stat(follow_symlinks=False)
                    # Package managers link one file into many places.
                    if info.st_nlink > 1:
                        if (info.st_dev, info.st_ino) in seen:
                            continue
                        seen.add((info.st_dev, info.st_ino))
                    # Windows has no block count.
                    blocks = getattr(info, "st_blocks", None)
                    total += info.st_size if blocks is None else blocks * _BLOCK
    return total


def _worktree_folders(engine: Engine) -> list[Path]:
    """List the folders with the worktrees that Skynet and its chat engine made.

    The user can choose any folder for new worktrees, and it can hold other things. So below such a
    folder only the recorded worktrees count.

    Args:
        engine: The chat database.

    Returns:
        The real folders; none is inside another one.
    """
    folders = {Path.home() / ".skynet" / "worktrees"}
    if settings.engine_data_dir:
        folders.add(Path(settings.engine_data_dir) / "worktrees")
    with Session(engine) as session:
        recorded = session.scalars(select(ChatWorktreeModel.worktree_path).distinct())
        folders.update(Path(path) for path in recorded if path and worktrees.is_managed(path))
    real = {Path(os.path.realpath(folder)) for folder in folders}
    return [folder for folder in real if not any(parent in real for parent in folder.parents)]


def _database_size(engine: Engine) -> int | None:
    """Ask PostgreSQL for the size of the app's database.

    Args:
        engine: The chat database.

    Returns:
        The bytes, or None for another kind of database.
    """
    if engine.dialect.name != "postgresql":
        return None
    with engine.connect() as connection:
        return connection.scalar(select(func.pg_database_size(func.current_database())))


def measure(engine: Engine) -> StorageSizes:
    """Measure every part once.

    Args:
        engine: The chat database.

    Returns:
        The sizes.
    """
    trees = _worktree_folders(engine)
    engine_files = app_files = 0
    if settings.engine_data_dir:
        data = Path(os.path.realpath(settings.engine_data_dir))
        engine_files = folder_size(data, [*trees, *(data / file for file in _ENGINE_DATABASE)])
    if settings.local_state_dir:
        app_files = folder_size(Path(os.path.realpath(settings.local_state_dir)), trees)
    return {
        "worktrees": sum(folder_size(folder) for folder in trees),
        "engine_files": engine_files,
        "app_files": app_files,
        "app_database": _database_size(engine),
    }
