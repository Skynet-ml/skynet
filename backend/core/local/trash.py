"""Move files and folders of the user to a trash, where the user can get them back.

A Mac has a Trash with a command. Windows and Linux get a ``trash`` folder in the app's own data
folder, as ``cli_accounts`` does it. Nothing here deletes for good.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from ..config import settings
from ..platform_compat import is_link

_TRASH = "/usr/bin/trash"
_TIMEOUT_SECONDS = 30


def move_to_trash(paths: list[Path]) -> None:
    """Move files or folders to the trash.

    Args:
        paths: What to move.

    Raises:
        OSError: One is still in its place. It is whole, and the ones before it are in the trash.
    """
    for path in paths:
        if sys.platform != "darwin":
            _to_app_trash(path)
        elif Path(_TRASH).is_file():
            try:
                subprocess.run([_TRASH, str(path)], capture_output=True, timeout=_TIMEOUT_SECONDS, check=False)
            except subprocess.SubprocessError as error:
                raise OSError("trash") from error
        else:
            # macOS 14 and older have no ``trash`` command.
            shutil.move(path, Path.home() / ".Trash" / f"{path.name} {uuid.uuid4().hex}")
        if os.path.lexists(path):
            raise OSError("trash")


def _to_app_trash(path: Path) -> None:
    """Move a file or folder to the ``trash`` folder of the app.

    Args:
        path: What to move.

    Raises:
        OSError: The trash folder is a link, a program holds the file, or it is on another drive.
    """
    trash = Path(settings.local_state_dir).absolute() / "trash"
    if is_link(trash):
        raise OSError("trash")
    trash.mkdir(mode=0o700, parents=True, exist_ok=True)
    trash.chmod(0o700)
    # Not ``shutil.move``: when a program holds a file, it copies the folder and deletes only a part of it.
    path.rename(trash / f"{path.name}-{uuid.uuid4().hex}")
