"""Keep an older chat server away from data that a newer one changed.

The chat server does not always refuse a database of a newer version, so this module compares versions before each start
of the engine. The bundle names its version in ``engine.json``, and the data folder holds the version that used it last.
"""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_RECORD = "skynet-version.json"
# They can be very large, and a new version of the chat server does not convert them.
_NOT_IN_BACKUP = {"worktrees", "caches"}


class DataGuardError(Exception):
    """The engine must not start with this data. The text is for the user."""


@dataclass(frozen=True)
class Version:
    """One version of the chat server. ``date`` is the UTC time of the commit, so the text order is the time order."""

    commit: str
    date: str


def bundle_version(entry: str) -> Version | None:
    """Read the version of the chat server in the bundle.

    Args:
        entry: The entry file of the engine.

    Returns:
        The version, or ``None`` for a development folder, which has no ``engine.json``.
    """
    return _version(_read(Path(entry).with_name("engine.json")))


def prepare(data_dir: Path, version: Version) -> None:
    """Check the data before a start, and copy it before a newer chat server opens it.

    Args:
        data_dir: The data folder of the engine.
        version: The version of the bundle.

    Raises:
        DataGuardError: The data is newer than the bundle, or the copy failed.
    """
    record = _read(data_dir / _RECORD)
    last = _version(record)
    if last is not None and last.commit == version.commit:
        return
    if last is not None and last.date > version.date:
        raise DataGuardError("A newer version of the app changed the chat data. Update the app to use local chats.")
    backup = data_dir.with_name(f"{data_dir.name}-backup")
    try:
        # After an update that never became ready, the data can be half converted and the copy is the good one.
        half_converted = last is not None and not record.get("ready") and backup.exists()
        if not half_converted and data_dir.is_dir() and any(data_dir.iterdir()):
            _back_up(data_dir, backup)
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Written before the start: a server that stops during the conversion leaves changed data too.
        _write(data_dir, version, ready=False)
    except OSError as error:
        logger.exception("The copy of the chat data failed")
        raise DataGuardError(
            "The app could not copy the chat data before the update. Check the free disk space and start the app again."
        ) from error


def mark_ready(data_dir: Path, version: Version) -> None:
    """Record that this version opened the data without a problem.

    Args:
        data_dir: The data folder of the engine.
        version: The version of the bundle.
    """
    try:
        _write(data_dir, version, ready=True)
    except OSError:
        # The record from before the start already protects the data.
        logger.warning("The version of the chat data was not recorded", exc_info=True)


def _back_up(data_dir: Path, backup: Path) -> None:
    """Copy the data folder and replace the copy from before.

    Args:
        data_dir: The data folder of the engine.
        backup: The folder of the copy.
    """
    unfinished = backup.with_name(f"{backup.name}.tmp")
    if unfinished.exists():
        shutil.rmtree(unfinished)

    def ignore(folder: str, names: list[str]) -> set[str]:
        """Leave out the large folders at the top.

        Args:
            folder: The folder that is copied.
            names: Its entries.

        Returns:
            The entries to leave out.
        """
        return _NOT_IN_BACKUP.intersection(names) if Path(folder) == data_dir else set()

    shutil.copytree(data_dir, unfinished, symlinks=True, ignore=ignore)
    if backup.exists():
        shutil.rmtree(backup)
    unfinished.rename(backup)


def _read(file: Path) -> dict[str, Any]:
    """Read a JSON object.

    Args:
        file: The file.

    Returns:
        The object; empty when the file is missing or damaged.
    """
    try:
        value = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _version(value: dict[str, Any]) -> Version | None:
    """Take the version out of a file's content.

    Args:
        value: The content.

    Returns:
        The version, or ``None`` when it is not complete.
    """
    commit, date = value.get("t3Commit"), value.get("t3CommitDate")
    return Version(commit, date) if isinstance(commit, str) and isinstance(date, str) else None


def _write(data_dir: Path, version: Version, *, ready: bool) -> None:
    """Write the record in one step, so that a crash leaves no half file.

    Args:
        data_dir: The data folder of the engine.
        version: The version of the bundle.
        ready: Whether the chat server became ready with this data.
    """
    unfinished = data_dir / f"{_RECORD}.tmp"
    unfinished.write_text(json.dumps({"t3Commit": version.commit, "t3CommitDate": version.date, "ready": ready}))
    unfinished.replace(data_dir / _RECORD)
