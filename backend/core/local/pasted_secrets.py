"""Keep an API key that the user pasted into the composer out of the chat.

The key goes to a private file on this computer, and the message holds only the path of that file. The agent's
commands can read the file for a day. The key itself is never in a chat, in a log or in the database.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from uuid import uuid4

from ..config import settings

FOLDER = Path("secrets") / "files"
LIFETIME_SECONDS = 24 * 60 * 60.0
_NAME = re.compile(r"[0-9a-f]{32}")


def _folder() -> Path:
    """Name the folder of the files.

    Returns:
        The folder.
    """
    return Path(settings.local_state_dir) / FOLDER


def store(value: str) -> Path:
    """Save one key in a new file that only the user can read.

    Args:
        value: The key.

    Returns:
        The file.
    """
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / uuid4().hex
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        file.write(value)
    return path


def sweep() -> None:
    """Remove the files that are older than a day. Nothing else in the folder is touched."""
    folder = _folder()
    if not folder.is_dir():
        return
    for path in folder.iterdir():
        if _NAME.fullmatch(path.name) and time.time() - path.lstat().st_mtime > LIFETIME_SECONDS:
            path.unlink(missing_ok=True)
