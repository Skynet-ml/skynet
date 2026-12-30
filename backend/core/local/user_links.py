"""Link the user's own setup into a private profile folder, so that a CLI there still sees it."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from core.platform_compat import IS_WINDOWS, is_link

try:
    import _winapi
except ImportError:
    # Only Windows has this module.
    _winapi: Any = None

logger = logging.getLogger(__name__)


def link_target(link: Path) -> Path:
    """Read where a link points.

    Args:
        link: A symbolic link or a Windows junction.

    Returns:
        The path, without the prefix that Windows adds to it.
    """
    return Path(str(link.readlink()).removeprefix("\\\\?\\"))


def link(source: Path, target: Path, directory: bool) -> None:
    """Point ``target`` at ``source``, or remove the link when the source is gone (T3 ``linkAntigravityUserConfig``).

    Args:
        source: The entry in the user's own folder.
        target: The entry in the private profile.
        directory: Whether the entry is a folder.
    """
    # Behind a linked folder, the entry is the user's own.
    if is_link(target.parent):
        return
    try:
        exists = source.is_dir() if directory else source.is_file()
        if is_link(target):
            if exists and link_target(target) == source:
                return
            target.unlink()
        elif target.is_dir() and not any(target.iterdir()):
            target.rmdir()
        elif target.is_file() and target.stat().st_size == 0:
            target.unlink()
        if exists and not target.exists():
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if IS_WINDOWS and directory:
                # A symbolic link needs a special right there; a junction does not (T3 does the same).
                _winapi.CreateJunction(str(source), str(target))
            else:
                target.symlink_to(source, target_is_directory=directory)
    except OSError as exc:
        logger.warning("could not link the profile entry %s: %s", target.name, exc.strerror)
